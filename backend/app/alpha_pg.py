"""PostgreSQL-backed Alpha application and administrator command."""

import logging
import re
import sys
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool

from app import metrics
from app.alpha import create_alpha_app
from app.api.alpha_health import PersistenceHealth
from app.api.alpha_http import ApiError, _error_response
from app.api.alpha_openapi import configure_alpha_openapi
from app.api.v1.pg_auth import PgAuth, build_pg_auth_routes
from app.api.v1.pg_chats import build_pg_chat_routes
from app.api.v1.pg_documents import build_pg_document_routes
from app.api.v1.security import build_route_guard
from app.auth.provision_cli import create_stand_account_command
from app.auth.recovery_cli import reset_password_command
from app.core.alpha_config import AlphaSettings
from app.domain.chats import ScopeError
from app.domain.documents import DocumentLimits
from app.domain.exceptions import (
    BlobTooLarge,
    ConflictError,
    DeleteForbidden,
    Forbidden,
    InsufficientStorage,
    NotFound,
    OwnershipTransferRequired,
    QuotaExceeded,
    StorageLayerError,
    StorageUnavailable,
    VersionConflict,
)
from app.legacy import (
    database_owner,
    database_probe_transaction,
    legacy_guard,
    validate_database_owner,
)
from app.llm.mock import MockLLM
from app.llm.ollama import OllamaLLMAdapter
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.retrieval.providers import Providers
from app.services.errors import ServiceError
from app.services.workspace_access import require_workspace

logger = logging.getLogger("uvicorn.error.findocs")
REVISION = "0016_recovery_replay"


def create_postgres_app(settings: AlphaSettings | None = None, *, llm=None):
    config = settings or AlphaSettings()
    if config.database_url is None or config.cursor_secret is None:
        raise ValueError("Требуются FINDOCS_DATABASE_URL и FINDOCS_CURSOR_SECRET.")
    app_engine = create_db_engine(config.database_url.get_secret_value())
    factory = UnitOfWorkFactory(app_engine)
    storage = LocalBlobStorage(config.blob_dir, min_free_bytes=config.min_free_disk_gb * 1024**3)
    auth = PgAuth(factory, config)
    providers = Providers(config)
    secret = config.cursor_secret.get_secret_value().encode()
    if not secret:
        raise ValueError("FINDOCS_CURSOR_SECRET не может быть пустым.")
    limits = DocumentLimits(config.max_documents, config.max_storage_bytes)
    if llm is None:
        llm = OllamaLLMAdapter(config) if config.llm_provider == "ollama" else MockLLM()

    def probe():
        if (config.blob_dir / "restore_in_progress").exists():
            return PersistenceHealth("fail", "fail", "fail")
        db, migrations = "fail", "fail"
        try:
            with database_probe_transaction(factory) as uow:
                uow.conn.execute(text("SELECT 1"))
                db = "ok"
                revision = uow.conn.execute(text("SELECT version_num FROM findocs.alembic_version"))
                if revision.scalars().all() == [REVISION]:
                    validate_database_owner(uow, config.auth_mode)
                    migrations = "ok"
        except OperationalError:
            db, migrations = "fail", "fail"
        except Exception:
            migrations = "fail"
        return PersistenceHealth(db, migrations, "ok" if storage.is_available() else "fail")

    async def check_persistence():
        return await run_in_threadpool(probe)

    @asynccontextmanager
    async def lifespan(_application):
        try:
            with metrics.scrape(config.metrics_port):
                yield
        finally:
            providers.close()
            app_engine.dispose()

    async def verify_database_mode():
        try:
            return await run_in_threadpool(database_owner, factory, config.auth_mode)
        except Exception as exc:
            raise ApiError(503, "service_unavailable", "Хранилище недоступно.") from exc

    guard = (
        legacy_guard(None, config.allowed_origins, resolve_owner=verify_database_mode)
        if config.auth_mode == "legacy_single_user"
        else build_route_guard(config.allowed_origins, auth.resolve)
    )

    async def upload_preflight(request: Request):
        if config.auth_mode == "accounts":
            await verify_database_mode()
        await guard(request)
        try:
            workspace_id = UUID(request.path_params["workspace_id"])
        except ValueError as exc:
            raise ApiError(422, "validation_error", "Некорректный идентификатор.") from exc

        def check():
            with factory.begin(request.state.session.user_id) as uow:
                require_workspace(
                    uow, request.state.session.user_id, workspace_id, action="document.write"
                )
            auth.throttle(f"upload:{request.state.session.user_id}", 30, 60)

        await run_in_threadpool(check)

    app = create_alpha_app(
        config,
        check_persistence=check_persistence,
        resolve_session=auth.resolve,
        lifespan=lifespan,
        prerequisite_guard=verify_database_mode if config.auth_mode == "accounts" else None,
        local_legacy_guard=(guard if config.auth_mode == "legacy_single_user" else None),
        routes=(
            *((build_pg_auth_routes(auth),) if config.auth_mode == "accounts" else ()),
            build_pg_document_routes(
                factory,
                storage,
                limits,
                secret,
                upload_preflight,
                invitation_throttle=auth.throttle,
                auth=auth,
                workspace_delete_days=config.workspace_delete_days,
                allowed_origins=config.allowed_origins,
            ),
            build_pg_chat_routes(
                factory,
                storage,
                llm,
                secret,
                config.llm_max_concurrency,
                config.chat_history_turns,
                providers=providers,
                mode=config.retriever,
                diagnostics=config.search_diagnostics
                and config.env in ("dev", "test")
                and config.auth_mode == "accounts",
                guard=guard if config.auth_mode == "accounts" else None,
            ),
        ),
    )

    @app.middleware("http")
    async def restore_guard(request, call_next):
        if (
            request.url.path not in ("/api/ready", "/api/health")
            and (config.blob_dir / "restore_in_progress").exists()
        ):
            from app.api.alpha_http import _request_id

            request.state.request_id = _request_id()
            response = _error_response(
                request, ApiError(503, "service_unavailable", "Восстановление данных.")
            )
            response.headers["X-Request-ID"] = request.state.request_id
            response.headers["Cache-Control"] = "no-store"
            return response
        return await call_next(request)

    @app.exception_handler(ApiError)
    async def application_error(request: Request, exc: ApiError):
        route = request.scope.get("route")
        action = getattr(route, "operation_id", None)
        if exc.status in (403, 404) and action:
            session = getattr(request.state, "session", None)
            try:
                await run_in_threadpool(
                    auth.audit,
                    "access.denied",
                    user_id=session.user_id if session else None,
                    request_id=request.state.request_id,
                    outcome="denied",
                    meta={"action": action, "status": exc.status},
                )
            except Exception as audit_error:
                metrics.event(
                    logger, logging.WARNING, type(audit_error).__name__, request.state.request_id
                )
        return _error_response(request, exc)

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError):
        status = {
            "workspace_not_found": 404,
            "forbidden": 403,
            "workspace_archived": 409,
            "format_mismatch": 415,
            "empty_file": 422,
            "file_too_large": 413,
            "validation_error": 422,
            "scope_required": 422,
            "scope_empty": 422,
            "question_too_long": 422,
            "idempotency_mismatch": 422,
            "message_in_progress": 409,
            "chat_archived": 409,
            "chat_busy": 409,
            "context_changed": 409,
            "too_many_requests": 429,
            "llm_unavailable": 503,
            "llm_timeout": 504,
            "service_unavailable": 503,
        }.get(exc.code)
        if status is None:
            metrics.event(logger, logging.ERROR, type(exc).__name__, request.state.request_id)
            return await application_error(
                request, ApiError(500, "internal_error", "Внутренняя ошибка сервера.")
            )
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
        return await application_error(
            request, ApiError(status, exc.code, exc.message, details=exc.details, headers=headers)
        )

    @app.exception_handler(StorageLayerError)
    async def storage_error(request: Request, exc: StorageLayerError):
        code, details = exc.code, dict(exc.details)
        message = "Не удалось выполнить запрос."
        if isinstance(exc, ScopeError):
            status = 409 if code in ("document_not_ready", "no_ready_documents") else 422
            name = "invalid_document_ids" if code == "scope_invalid" else "document_ids"
            if exc.ids:
                details[name] = [str(identifier) for identifier in exc.ids]
        elif isinstance(exc, NotFound):
            status = 410 if code == "source_unavailable" else 404
        elif isinstance(exc, (VersionConflict, ConflictError, QuotaExceeded)):
            status = 409
            if isinstance(exc, VersionConflict):
                details["current_version"] = exc.current_version
            elif isinstance(exc, QuotaExceeded):
                details.update(limit=exc.limit, used=exc.used)
            elif isinstance(exc, OwnershipTransferRequired):
                details["workspace_ids"] = [str(identifier) for identifier in exc.workspace_ids]
            elif code == "chat_busy":
                details["retry_after_seconds"] = 1
        elif isinstance(exc, BlobTooLarge):
            status, code = 413, "payload_too_large"
        elif isinstance(exc, InsufficientStorage):
            status, code, message = 507, exc.code, str(exc)
        elif isinstance(exc, StorageUnavailable):
            cause = exc.__cause__
            number = getattr(cause, "errno", None)
            safe_number = number if isinstance(number, int) else None
            safe_code = exc.code if re.fullmatch(r"[a-z_]{1,48}", exc.code) else "storage_error"
            metrics.event(
                logger,
                logging.ERROR,
                f"{safe_code}.{type(cause).__name__} errno={safe_number}",
                request.state.request_id,
            )
            status, code = 503, "service_unavailable"
        elif isinstance(exc, (DeleteForbidden, Forbidden)):
            status, code = 403, "forbidden"
            if isinstance(exc, DeleteForbidden):
                details["reason"] = "not_uploader"
        else:
            status, code, message = 500, "internal_error", "Внутренняя ошибка сервера."
            cause = exc.__cause__
            sqlstate = getattr(getattr(cause, "orig", None), "sqlstate", None)
            if not isinstance(sqlstate, str) or re.fullmatch(r"[0-9A-Z]{5}", sqlstate) is None:
                sqlstate = "unknown"
            metrics.event(
                logger,
                logging.ERROR,
                f"{type(exc).__name__} sqlstate={sqlstate}",
                request.state.request_id,
            )
        return await application_error(request, ApiError(status, code, message, details=details))

    @app.exception_handler(OperationalError)
    async def unavailable(request: Request, _exc: OperationalError):
        return _error_response(
            request, ApiError(503, "service_unavailable", "Хранилище недоступно.")
        )

    configure_alpha_openapi(app, accounts=config.auth_mode == "accounts")
    return app


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in {"reset-password", "create-stand-account"}:
        raise SystemExit(
            "Использование: python -m app.alpha_pg reset-password --email EMAIL "
            "или create-stand-account --email EMAIL --name ИМЯ"
        )
    config = AlphaSettings()
    if config.worker_database_url is None:
        raise SystemExit("Требуется FINDOCS_WORKER_DATABASE_URL.")
    engine = create_db_engine(config.worker_database_url.get_secret_value())
    auth = PgAuth(UnitOfWorkFactory(engine, engine), config)
    try:
        if sys.argv[1] == "create-stand-account":
            return create_stand_account_command(sys.argv[2:], auth)
        return reset_password_command(
            sys.argv[2:],
            issue_recovery=auth.issue_recovery,
            audit_refusal=lambda: auth.audit("auth.reset_refused", outcome="denied"),
            env=config.env,
            stdin=sys.stdin,
            stdout=sys.stdout,
            stderr=sys.stderr,
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())

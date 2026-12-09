from __future__ import annotations

from typing import NoReturn

from sqlalchemy.exc import DBAPIError, OperationalError

from app.domain.exceptions import (
    ConflictError,
    DeleteForbidden,
    IntegrityViolation,
    NotFound,
    QuotaExceeded,
    StorageLayerError,
    StorageUnavailable,
)

CONSTRAINT_MAP: dict[str, tuple[type[StorageLayerError], str]] = {
    "users_email_uq": (ConflictError, "email_taken"),
    "auth_sessions_token_hash_key": (ConflictError, "session_token_collision"),
    "one_time_tokens_token_hash_key": (ConflictError, "token_collision"),
    "one_time_tokens_one_live_uq": (ConflictError, "live_token_exists"),
    "jobs_active_dedup_uq": (ConflictError, "document_processing"),
    "documents_folder_same_ws": (NotFound, "folder_not_found"),
    "folders_name_in_parent_uq": (ConflictError, "folder_name_taken"),
    "chat_messages_idem_uq": (ConflictError, "idempotency_conflict"),
    "chat_messages_one_pending_uq": (ConflictError, "chat_busy"),
}

_UNAVAILABLE_SQLSTATES = frozenset({"08000", "08003", "08006", "57P01", "57P02", "57P03"})


def translate_db_error(exc: DBAPIError) -> NoReturn:
    """Переводит ошибку PostgreSQL/SQLAlchemy в доменное исключение."""
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None) if diag is not None else None
    msg = str(orig or exc)

    if isinstance(exc, OperationalError) or sqlstate in _UNAVAILABLE_SQLSTATES:
        raise StorageUnavailable("db_unavailable", "База данных временно недоступна.") from exc

    if sqlstate == "42501" and "document_delete_forbidden" in msg:
        raise DeleteForbidden(
            "not_uploader", "Удалять документ может только автор или owner."
        ) from exc

    if constraint == "workspace_members_max_100_per_user":
        raise QuotaExceeded("workspace_limit_reached", limit=100, used=100) from exc

    if constraint and constraint in CONSTRAINT_MAP:
        err_cls, code = CONSTRAINT_MAP[constraint]
        raise err_cls(code, f"Нарушено ограничение {constraint}") from exc

    raise IntegrityViolation(
        constraint or sqlstate or "unknown",
        f"Неожиданная ошибка БД (sqlstate={sqlstate}, constraint={constraint})",
    ) from exc

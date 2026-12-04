"""Alpha account and session flows using the A4 repositories."""

import asyncio
import hmac
import os
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.api.alpha_http import ApiError
from app.api.v1.auth import (
    CSRF_COOKIE,
    ChangePassword,
    Login,
    PasswordConfirm,
    Profile,
    Register,
    SetPassword,
    network,
)
from app.api.v1.postgres import workspace_rows
from app.api.v1.responses import (
    AuthResponse,
    RecoveryCodeResponse,
    RegisterResponse,
    SessionList,
    User,
    errors,
)
from app.api.v1.security import SESSION_COOKIE, ActiveSession
from app.auth.alpha import Account, AuthService, MemoryAuthRepository, digest, now, timestamp
from app.core.alpha_config import AlphaSettings
from app.repositories.uow import UnitOfWorkFactory

SESSION_COOKIE_HEADERS = {"Set-Cookie": {"schema": {"type": "string"}}}


def user_view(user):
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "created_at": timestamp(user.created_at),
    }


def name_of(raw):
    name = raw.strip()
    if not name or not name.isprintable():
        raise ApiError(422, "validation_error", "Некорректное имя.")
    return name


def cookies(response, token, csrf):
    for name, value in ((SESSION_COOKIE, token), (CSRF_COOKIE, csrf)):
        response.set_cookie(
            name,
            value,
            secure=True,
            httponly=name == SESSION_COOKIE,
            samesite="lax",
            path="/",
            max_age=7 * 86400,
        )


def clear(response):
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        response.delete_cookie(name, secure=True, httponly=name == SESSION_COOKIE, path="/")


class PgAuth:
    def __init__(self, factory: UnitOfWorkFactory, config: AlphaSettings):
        self.factory = factory
        self.config = config
        self.passwords = AuthService(
            MemoryAuthRepository(),
            config.argon2_max_concurrency,
            registration_open=False,
            max_users=0,
        )

        self.passwords.environment = config.env
        if config.password_blocklist is not None:
            lines = config.password_blocklist.read_text(encoding="utf-8").splitlines()
            entries = frozenset(line.casefold() for line in lines if line)
            if config.env == "stand" and len({line for line in lines if line}) < 100_000:
                raise ValueError("Для stand нужен список минимум из 100 000 паролей.")
            self.passwords.blocklist |= entries

    def create_account(self, uow, email, name, password_hash, recovery_code):
        uow.conn.execute(text("SELECT pg_advisory_xact_lock(822651)"))
        count = uow.conn.execute(
            text("SELECT count(*) FROM findocs.users WHERE NOT is_system AND status != 'deleted'")
        ).scalar_one()
        if count >= self.config.max_users:
            raise ApiError(403, "registration_closed", "Достигнут лимит аккаунтов.")
        return uow.users.create_with_personal_workspace(
            user_id=uuid4(),
            workspace_id=uuid4(),
            email=email,
            password_hash=password_hash,
            recovery_code_hash=digest(recovery_code),
            display_name=name,
        )

    def audit(self, action, *, user_id=None, request_id=None, outcome="success", meta=None):
        with self.factory.begin(user_id) as uow:
            uow.audit.add(
                actor_user_id=user_id,
                workspace_id=None,
                action=action,
                request_id=request_id,
                outcome=outcome,
                meta={} if meta is None else meta,
            )
            uow.commit()

    def session(self, request):
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return None
        with self.factory.begin() as uow:
            return uow.sessions.get_active_by_token_hash(digest(token), now=now())

    async def resolve(self, token: str):
        def read():
            with self.factory.begin() as uow:
                current, token_hash = now(), digest(token)
                session = uow.sessions.get_active_by_token_hash(token_hash, now=current)
                if session is None:
                    if uow.sessions.is_expired_or_revoked(token_hash, now=current):
                        raise ApiError(401, "session_expired", "Войди снова.")
                    return None
                uow.sessions.touch(
                    session.id, now=now(), new_idle_expires_at=now() + timedelta(hours=12)
                )
                uow.commit()
                return ActiveSession(session.user_id, session.csrf_token_hash)

        return await run_in_threadpool(read)

    @staticmethod
    def lock_user(uow, user_id):
        # Recovery operations must lock the user before touching its token rows.
        uow.conn.execute(
            text("SELECT id FROM findocs.users WHERE id=:uid FOR UPDATE"),
            {"uid": user_id},
        )
        return uow.users.get_by_id(user_id)

    @staticmethod
    def require_unlocked(state, current):
        if state is not None and state.is_locked(current):
            raise ApiError(
                429,
                "too_many_requests",
                "Слишком много запросов.",
                headers={
                    "Retry-After": str(max(1, int((state.locked_until - current).total_seconds())))
                },
            )

    def login_delay(self, pair_key, email_key):
        with self.factory.begin() as uow:
            pair = uow.throttle.get_state(pair_key)
            email = uow.throttle.get_state(email_key)
        current = now()
        self.require_unlocked(pair, current)
        return bool(email and email.is_locked(current))

    def record_login_failure(self, pair_key, email_key):
        current = now()
        with self.factory.begin() as uow:
            for key, threshold, seconds in ((pair_key, 5, 900), (email_key, 20, 3600)):
                uow.throttle.register_attempt(
                    key,
                    now=current,
                    window_seconds=seconds,
                    max_attempts=threshold,
                    lock_seconds=seconds,
                )
            uow.commit()

    def check_throttle(self, key):
        with self.factory.begin() as uow:
            state = uow.throttle.get_state(key)
        self.require_unlocked(state, now())

    def record_attempt(self, key, threshold, seconds):
        current = now()
        with self.factory.begin() as uow:
            state = uow.throttle.register_attempt(
                key,
                now=current,
                window_seconds=seconds,
                max_attempts=threshold,
                lock_seconds=seconds,
            )
            uow.commit()
        return state, current

    def throttle(self, key, limit, seconds):
        state, current = self.record_attempt(key, limit + 1, seconds)
        self.require_unlocked(state, current)

    def new_session(self, uow, user_id, request):
        current = now()
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        session = uow.sessions.create(
            session_id=uuid4(),
            user_id=user_id,
            token_hash=digest(token),
            csrf_token_hash=digest(csrf),
            idle_expires_at=current + timedelta(hours=12),
            expires_at=current + timedelta(days=7),
            user_agent=request.headers.get("user-agent", "")[:256] or None,
            ip_prefix=None,
            now=current,
        )
        return token, csrf, session

    def issue_recovery(self, email, recovery_code, *, operator: str | None = None):
        if operator is None:
            if os.name == "posix":
                import pwd

                operator = pwd.getpwuid(os.geteuid()).pw_name
            else:
                operator = os.getlogin()
        key = f"recovery:{digest(email).hex()}"
        self.check_throttle(key)
        with self.factory.begin_service() as uow:
            found = uow.users.get_by_email(email)
            user = self.lock_user(uow, found.id) if found else None
            self.require_unlocked(uow.throttle.get_state(key), now())
            if (
                user is None
                or user.status != "active"
                or user.recovery_code_hash is None
                or not hmac.compare_digest(
                    user.recovery_code_hash, digest(recovery_code.strip().upper())
                )
            ):
                uow.throttle.register_attempt(
                    key,
                    now=now(),
                    window_seconds=86400,
                    max_attempts=5,
                    lock_seconds=86400,
                )
                uow.audit.add(
                    actor_user_id=None,
                    workspace_id=None,
                    action="auth.recovery_code_failed",
                    target_type="user" if user else None,
                    target_id=user.id if user else None,
                    outcome="denied",
                    meta={"operator": operator},
                )
                uow.commit()
                raise ApiError(400, "invalid_recovery_code", "Неверный код восстановления.")
            token = secrets.token_urlsafe(32)
            current = now()
            uow.tokens.issue(
                token_id=uuid4(),
                user_id=user.id,
                purpose="password_reset",
                token_hash=digest(token),
                issued_via="admin_cli",
                issued_by=operator,
                expires_at=current + timedelta(minutes=30),
                now=current,
            )
            uow.audit.add(
                actor_user_id=None,
                workspace_id=None,
                action="auth.reset_issued",
                target_type="user",
                target_id=user.id,
                meta={"operator": operator},
            )
            uow.throttle.reset(key)
            uow.commit()
            return token


def build_pg_auth_routes(service: PgAuth) -> APIRouter:
    router = APIRouter()
    factory = service.factory

    def payload(user, workspace, session, csrf):
        return {
            "user": user_view(user),
            "personal_workspace_id": workspace,
            "session_expires_at": timestamp(min(session.expires_at, session.idle_expires_at)),
            "csrf_token": csrf,
        }

    @router.post(
        "/auth/register",
        operation_id="register",
        status_code=201,
        response_model=RegisterResponse,
        responses=errors(403, 409, 422, 429) | {201: {"headers": SESSION_COOKIE_HEADERS}},
        openapi_extra={"security": []},
    )
    async def register(body: Register, request: Request, response: Response):
        if service.config.registration_mode != "open":
            raise ApiError(403, "registration_closed", "Регистрация закрыта.")
        await run_in_threadpool(service.throttle, f"register:{network(request)}", 5, 3600)
        email, name = body.email.casefold(), name_of(body.display_name)
        hashed = await service.passwords.hash_password(body.password, email, name)
        code = service.passwords.recovery_code()

        def create():
            with factory.begin() as uow:
                record = service.create_account(uow, email, name, hashed, code)
                token, csrf, session = service.new_session(uow, record.user.id, request)
                uow.audit.add(
                    actor_user_id=record.user.id,
                    workspace_id=record.personal_workspace_id,
                    action="auth.registered",
                    request_id=request.state.request_id,
                )
                uow.commit()
                return record, token, csrf, session

        record, token, csrf, session = await run_in_threadpool(create)
        cookies(response, token, csrf)
        return payload(record.user, record.personal_workspace_id, session, csrf) | {
            "recovery_code": code
        }

    @router.post(
        "/auth/login",
        operation_id="login",
        response_model=AuthResponse,
        responses=errors(401, 403, 422, 429) | {200: {"headers": SESSION_COOKIE_HEADERS}},
        openapi_extra={"security": []},
    )
    async def login(body: Login, request: Request, response: Response):
        email = body.email.casefold()
        email_hash = digest(email).hex()
        pair_key = f"login:pair:{email_hash}:{network(request)}"
        email_key = f"login:email:{email_hash}"
        if await run_in_threadpool(service.login_delay, pair_key, email_key):
            await asyncio.sleep(2)

        def lookup():
            with factory.begin() as uow:
                return uow.users.get_by_email(email)

        user = await run_in_threadpool(lookup)
        account = (
            Account(email, "", user.password_hash, b"")
            if user and user.status == "active"
            else None
        )
        try:
            stored_hash = await service.passwords.verify(account, body.password)
        except ApiError as exc:
            if exc.code != "invalid_credentials":
                raise
            await run_in_threadpool(service.record_login_failure, pair_key, email_key)
            await run_in_threadpool(
                service.audit,
                "auth.login_failed",
                request_id=request.state.request_id,
                outcome="denied",
                meta={"reason": "invalid_credentials"},
            )
            raise
        hashed = None
        if service.passwords.hasher.check_needs_rehash(stored_hash):
            hashed = await service.passwords._argon(service.passwords.hasher.hash, body.password)
        old = await run_in_threadpool(service.session, request)

        def start():
            with factory.begin(user.id) as uow:
                # Both accounts must be locked in the same order when switching users.
                ids = {user.id}
                if old is not None:
                    ids.add(old.user_id)
                locked = {uid: service.lock_user(uow, uid) for uid in sorted(ids)}
                fresh = locked[user.id]
                service.require_unlocked(uow.throttle.get_state(pair_key), now())
                if (
                    not fresh
                    or fresh.status != "active"
                    or fresh.password_hash != user.password_hash
                ):
                    raise ApiError(401, "invalid_credentials", "Неверный email или пароль.")
                if old is not None:
                    uow.sessions.revoke(old.id, user_id=old.user_id, reason="logout", now=now())
                rows = workspace_rows(uow, user.id)
                if not rows:
                    raise ApiError(503, "service_unavailable", "Личное пространство недоступно.")
                if hashed is not None:
                    uow.users.update_password(user.id, hashed)
                token, csrf, session = service.new_session(uow, user.id, request)
                uow.audit.add(
                    actor_user_id=user.id,
                    workspace_id=rows[0]["id"],
                    action="auth.login",
                    request_id=request.state.request_id,
                )
                uow.commit()
                return rows[0]["id"], token, csrf, session

        workspace, token, csrf, session = await run_in_threadpool(start)
        cookies(response, token, csrf)
        return payload(user, workspace, session, csrf)

    @router.get(
        "/auth/me", operation_id="getMe", response_model=AuthResponse, responses=errors(401, 403)
    )
    def me(request: Request):
        session = service.session(request)
        csrf = request.cookies.get(CSRF_COOKIE, "")
        if session is None:
            raise ApiError(401, "unauthenticated", "Требуется вход.")
        if not hmac.compare_digest(session.csrf_token_hash, digest(csrf)):
            raise ApiError(403, "csrf_failed", "Cookie CSRF недоступна.")
        with factory.begin(session.user_id) as uow:
            return payload(
                uow.users.get_by_id(session.user_id),
                workspace_rows(uow, session.user_id)[0]["id"],
                session,
                csrf,
            )

    @router.get(
        "/auth/sessions",
        operation_id="listSessions",
        response_model=SessionList,
        responses=errors(401),
    )
    def sessions(request: Request):
        current = service.session(request)
        if current is None:
            raise ApiError(401, "unauthenticated", "Требуется вход.")
        with factory.begin(current.user_id) as uow:
            return {
                "items": [
                    {
                        "id": row.id,
                        "current": row.id == current.id,
                        "created_at": timestamp(row.created_at),
                        "last_seen_at": timestamp(row.last_seen_at),
                        "expires_at": timestamp(min(row.expires_at, row.idle_expires_at)),
                        "user_agent": row.user_agent,
                    }
                    for row in uow.sessions.list_active(current.user_id, now=now())
                ]
            }

    def revoke_current(request, response, *, all_sessions=False, session_id=None):
        current = service.session(request)
        if current is None:
            raise ApiError(401, "unauthenticated", "Требуется вход.")
        with factory.begin(current.user_id) as uow:
            if all_sessions:
                uow.sessions.revoke_all_for_user(current.user_id, reason="logout_all", now=now())
            elif not uow.sessions.revoke(
                session_id or current.id, user_id=current.user_id, reason="logout", now=now()
            ):
                raise ApiError(404, "session_not_found", "Сессия не найдена.")
            uow.audit.add(
                actor_user_id=current.user_id,
                workspace_id=None,
                action="auth.logout",
                request_id=request.state.request_id,
            )
            uow.commit()
        if all_sessions or session_id in (None, current.id):
            clear(response)

    @router.post("/auth/logout", operation_id="logout", status_code=204, responses=errors(401, 403))
    def logout(request: Request, response: Response):
        revoke_current(request, response)

    @router.post(
        "/auth/logout-all", operation_id="logoutAll", status_code=204, responses=errors(401, 403)
    )
    def logout_all(request: Request, response: Response):
        revoke_current(request, response, all_sessions=True)

    @router.delete(
        "/auth/sessions/{session_id}",
        operation_id="revokeSession",
        status_code=204,
        responses=errors(401, 403, 404, 422),
    )
    def revoke(request: Request, response: Response, session_id: UUID):
        revoke_current(request, response, session_id=session_id)

    async def verified(request, password):
        session = await run_in_threadpool(service.session, request)
        if session is None:
            raise ApiError(401, "unauthenticated", "Требуется вход.")

        def read():
            with factory.begin(session.user_id) as uow:
                return uow.users.get_by_id(session.user_id)

        user = await run_in_threadpool(read)
        await service.passwords.verify(Account(user.email, "", user.password_hash, b""), password)
        return user, session

    @router.delete(
        "/users/me",
        operation_id="deleteMe",
        status_code=204,
        responses=errors(401, 403, 409),
    )
    async def delete_me(request: Request, response: Response, body: PasswordConfirm):
        user, session = await verified(request, body.password)

        def delete():
            with factory.begin(user.id) as uow:
                fresh = service.lock_user(uow, user.id)
                if (
                    fresh is None
                    or fresh.status != "active"
                    or fresh.password_hash != user.password_hash
                ):
                    raise ApiError(401, "invalid_credentials", "Подтверди пароль.")
                uow.users.delete_account(uow, session.user_id)
                uow.commit()

        await run_in_threadpool(delete)
        clear(response)

    @router.post(
        "/auth/password/change",
        operation_id="changePassword",
        status_code=204,
        responses=errors(401, 403, 422, 429),
    )
    async def change(request: Request, body: ChangePassword):
        user, session = await verified(request, body.current_password)
        hashed = await service.passwords.hash_password(
            body.new_password, user.email, user.display_name
        )

        def update():
            with factory.begin(user.id) as uow:
                fresh = service.lock_user(uow, user.id)
                if (
                    not fresh
                    or fresh.status != "active"
                    or fresh.password_hash != user.password_hash
                ):
                    raise ApiError(401, "invalid_credentials", "Пароль изменился.")
                uow.users.update_password(user.id, hashed)
                uow.sessions.revoke_all_for_user(
                    user.id, reason="password_changed", now=now(), except_session_id=session.id
                )
                uow.audit.add(
                    actor_user_id=user.id,
                    workspace_id=None,
                    action="auth.password_changed",
                    request_id=request.state.request_id,
                )
                uow.commit()

        await run_in_threadpool(update)

    @router.post(
        "/auth/recovery-code",
        operation_id="regenerateRecoveryCode",
        response_model=RecoveryCodeResponse,
        responses=errors(401, 403, 422, 429),
    )
    async def regenerate(request: Request, body: PasswordConfirm):
        user, _ = await verified(request, body.password)
        code = service.passwords.recovery_code()

        def update():
            with factory.begin(user.id) as uow:
                fresh = service.lock_user(uow, user.id)
                if (
                    not fresh
                    or fresh.status != "active"
                    or fresh.password_hash != user.password_hash
                ):
                    raise ApiError(401, "invalid_credentials", "Пароль изменился.")
                uow.users.set_recovery_code(user.id, digest(code))
                uow.audit.add(
                    actor_user_id=user.id,
                    workspace_id=None,
                    action="auth.recovery_code_regenerated",
                    request_id=request.state.request_id,
                )
                uow.commit()

        await run_in_threadpool(update)
        return {"recovery_code": code}

    @router.post(
        "/auth/password/set",
        operation_id="setPasswordWithToken",
        response_model=RecoveryCodeResponse,
        responses=errors(400, 403, 422, 429),
        openapi_extra={"security": []},
    )
    async def reset(request: Request, body: SetPassword):
        await run_in_threadpool(service.throttle, f"token:{network(request)}", 20, 3600)
        token_hash = digest(body.token)

        def check_token():
            with factory.begin() as uow:
                return uow.conn.execute(
                    text("""
                        SELECT u.email, u.display_name FROM findocs.one_time_tokens t
                        JOIN findocs.users u ON u.id=t.user_id AND u.status='active'
                        WHERE t.token_hash=:hash AND t.purpose='password_reset'
                          AND t.consumed_at IS NULL AND t.revoked_at IS NULL
                          AND t.expires_at>now()
                        """),
                    {"hash": token_hash},
                ).one_or_none()

        owner = await run_in_threadpool(check_token)
        if owner is None:
            raise ApiError(400, "invalid_or_expired_token", "Ссылка недействительна.")
        hashed = await service.passwords.hash_password(
            body.new_password, owner.email, owner.display_name
        )
        code = service.passwords.recovery_code()

        def update():
            with factory.begin() as uow:
                owner_id = uow.conn.execute(
                    text("""
                        SELECT user_id FROM findocs.one_time_tokens
                        WHERE token_hash=:hash AND purpose='password_reset'
                          AND consumed_at IS NULL AND revoked_at IS NULL AND expires_at>now()
                        """),
                    {"hash": token_hash},
                ).scalar_one_or_none()
                user = service.lock_user(uow, owner_id) if owner_id else None
                if user is None or user.status != "active":
                    raise ApiError(400, "invalid_or_expired_token", "Ссылка недействительна.")
                token = uow.tokens.consume(token_hash, purpose="password_reset", now=now())
                if token is None:
                    raise ApiError(400, "invalid_or_expired_token", "Ссылка недействительна.")
                service.passwords.validate_password(
                    body.new_password, user.email, user.display_name
                )
                uow.users.update_password(token.user_id, hashed)
                uow.users.set_recovery_code(token.user_id, digest(code))
                uow.sessions.revoke_all_for_user(token.user_id, reason="password_reset", now=now())
                uow.audit.add(
                    actor_user_id=token.user_id,
                    workspace_id=None,
                    action="auth.token_consumed",
                    request_id=request.state.request_id,
                )
                uow.commit()

        await run_in_threadpool(update)
        return {"recovery_code": code}

    @router.patch(
        "/users/me", operation_id="updateMe", response_model=User, responses=errors(401, 403, 422)
    )
    def update(request: Request, body: Profile):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            updated = uow.users.update_display_name(user, name_of(body.display_name))
            uow.commit()
        return user_view(updated)

    return router

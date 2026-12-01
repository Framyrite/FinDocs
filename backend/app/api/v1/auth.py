"""Alpha authentication HTTP routes."""

import asyncio
import hmac
import ipaddress
import re
from typing import Annotated
from uuid import UUID

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.json_schema import WithJsonSchema

from app.api.alpha_http import ApiError
from app.api.v1.security import SESSION_COOKIE
from app.auth.alpha import Account, AuthService, digest, now, timestamp

CSRF_COOKIE = "findocs_csrf"
LEGACY_ACCOUNT_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


def validate_utf8_text(value: str) -> str:
    if "\0" in value or any("\ud800" <= char <= "\udfff" for char in value):
        raise ValueError("Текст содержит недопустимые символы.")
    return value


TextValue = Annotated[str, AfterValidator(validate_utf8_text)]


def validate_account_email(email: str) -> str:
    validate_utf8_text(email)
    try:
        # Alpha uses synthetic .test addresses and never checks DNS at sign-in.
        validate_email(email, check_deliverability=False, test_environment=True)
    except EmailNotValidError as exc:
        if LEGACY_ACCOUNT_EMAIL.fullmatch(email) is None:
            raise ValueError("Некорректный email.") from exc
    return email


AccountEmail = Annotated[
    str,
    Field(max_length=254),
    AfterValidator(validate_account_email),
    WithJsonSchema({"type": "string", "format": "email", "maxLength": 254}),
]


class Login(Input):
    email: AccountEmail
    password: Annotated[str, Field(min_length=1, max_length=128)]


class Profile(Input):
    display_name: Annotated[str, Field(min_length=1, max_length=100)]


class Register(Login, Profile):
    password: str


class PasswordConfirm(Input):
    password: Annotated[str, Field(min_length=1, max_length=128)]


class ChangePassword(Input):
    current_password: Annotated[str, Field(min_length=1, max_length=128)]
    new_password: str


class SetPassword(Input):
    token: Annotated[str, Field(min_length=1, max_length=128)]
    new_password: str


def network(request: Request) -> str:
    try:
        address = ipaddress.ip_address(request.client.host if request.client else "")
        return str(
            ipaddress.ip_network((address, 24 if address.version == 4 else 48), strict=False)
        )
    except ValueError:
        return "local"


def build_auth_routes(service: AuthService) -> APIRouter:
    router = APIRouter()
    repo = service.repo

    def current(request: Request) -> Account:
        return repo.accounts[request.state.session.user_id]

    def auth_payload(account, session, csrf):
        return {
            "user": account.view(),
            "personal_workspace_id": account.workspace,
            "session_expires_at": timestamp(session.expiry()),
            "csrf_token": csrf,
        }

    def set_session(request, response, account):
        token, csrf, session = service.new_session(
            account, request.cookies.get(SESSION_COOKIE), request.headers.get("user-agent")
        )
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
        return auth_payload(account, session, csrf)

    def clear(response):
        for name in (SESSION_COOKIE, CSRF_COOKIE):
            response.delete_cookie(name, secure=True, httponly=name == SESSION_COOKIE, path="/")

    def profile_name(value):
        name = value.strip()
        if not name or not name.isprintable():
            raise ApiError(422, "validation_error", "Некорректное имя.")
        return name

    @router.post("/auth/register", operation_id="register", status_code=201)
    async def register(body: Register, request: Request, response: Response):
        repo.hit("register", network(request), 5, 3600)
        account, code = await service.register(
            body.email.casefold(), profile_name(body.display_name), body.password
        )
        return set_session(request, response, account) | {"recovery_code": code}

    @router.post("/auth/login", operation_id="login")
    async def login(body: Login, request: Request, response: Response):
        email = body.email.casefold()
        pair_key = f"{email}:{network(request)}"
        if repo.login_delay(pair_key, email):
            await asyncio.sleep(2)
        account = repo.accounts.get(repo.emails.get(email))
        try:
            stored = await service.verify(account, body.password)
        except ApiError as exc:
            if exc.code == "invalid_credentials":
                repo.record_login_failure(pair_key, email)
            raise
        hashed = None
        if service.hasher.check_needs_rehash(stored):
            hashed = await service._argon(service.hasher.hash, body.password)
        repo.login_delay(pair_key, email)
        if account.password != stored:
            raise ApiError(401, "invalid_credentials", "Неверный email или пароль.")
        if hashed is not None:
            account.password = hashed
        return set_session(request, response, account)

    @router.get("/auth/me", operation_id="getMe")
    async def me(request: Request):
        session = repo.sessions[digest(request.cookies[SESSION_COOKIE])]
        csrf = request.cookies.get(CSRF_COOKIE, "")
        if not hmac.compare_digest(digest(csrf), session.csrf):
            raise ApiError(403, "csrf_failed", "Cookie CSRF недоступна.")
        return auth_payload(current(request), session, csrf)

    @router.post("/auth/logout", operation_id="logout", status_code=204)
    async def logout(request: Request, response: Response):
        repo.sessions[digest(request.cookies[SESSION_COOKIE])].revoked = True
        clear(response)

    @router.post("/auth/logout-all", operation_id="logoutAll", status_code=204)
    async def logout_all(request: Request, response: Response):
        repo.revoke(current(request).id)
        clear(response)

    @router.get("/auth/sessions", operation_id="listSessions")
    async def list_sessions(request: Request):
        token = digest(request.cookies[SESSION_COOKIE])
        return {
            "items": [
                {
                    "id": session.id,
                    "current": key == token,
                    "created_at": timestamp(session.created),
                    "last_seen_at": timestamp(session.seen),
                    "expires_at": timestamp(session.expiry()),
                    "user_agent": session.agent,
                }
                for key, session in sorted(
                    repo.sessions.items(), key=lambda pair: pair[1].created, reverse=True
                )
                if session.user_id == current(request).id
                and not session.revoked
                and session.expiry() > now()
            ]
        }

    @router.delete("/auth/sessions/{session_id}", operation_id="revokeSession", status_code=204)
    async def revoke(request: Request, response: Response, session_id: UUID):
        for key, session in list(repo.sessions.items()):
            if (
                session.id == session_id
                and session.user_id == current(request).id
                and not session.revoked
            ):
                session.revoked = True
                if key == digest(request.cookies[SESSION_COOKIE]):
                    clear(response)
                return
        raise ApiError(404, "session_not_found", "Сессия не найдена.")

    @router.post("/auth/password/change", operation_id="changePassword", status_code=204)
    async def change_password(request: Request, body: ChangePassword):
        account = current(request)
        before = await service.verify(account, body.current_password)
        hashed = await service.hash_password(body.new_password, account.email, account.display_name)
        if account.password != before:
            raise ApiError(401, "invalid_credentials", "Неверный email или пароль.")
        account.password = hashed
        repo.revoke(account.id, except_token=request.cookies[SESSION_COOKIE])

    @router.post("/auth/recovery-code", operation_id="regenerateRecoveryCode")
    async def regenerate(request: Request, body: PasswordConfirm):
        account = current(request)
        await service.verify(account, body.password)
        code = service.recovery_code()
        account.recovery = digest(code)
        return {"recovery_code": code}

    @router.post("/auth/password/set", operation_id="setPasswordWithToken")
    async def set_password(body: SetPassword, request: Request):
        repo.hit("token", network(request), 20, 3600)
        return {"recovery_code": await service.reset(body.token, body.new_password)}

    @router.patch("/users/me", operation_id="updateMe")
    async def update(request: Request, body: Profile):
        account = current(request)
        account.display_name = profile_name(body.display_name)
        return account.view()

    return router

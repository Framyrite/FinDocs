"""Fail-closed route guard for the v1 API."""

import hashlib
import hmac
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from fastapi import Request

from app.api.alpha_http import ApiError

SESSION_COOKIE = "__Host-findocs_session"
GUEST_POST_PATHS = frozenset(
    {"/api/v1/auth/register", "/api/v1/auth/login", "/api/v1/auth/password/set"}
)
PUBLIC_GET_PATHS = frozenset({"/api/health", "/api/ready"})


@dataclass(frozen=True, slots=True)
class ActiveSession:
    user_id: UUID
    csrf_token_hash: bytes


type SessionResolver = Callable[[str], Awaitable[ActiveSession | None]]


def build_route_guard(
    allowed_origins: tuple[str, ...], resolve_session: SessionResolver
) -> Callable[[Request], Awaitable[None]]:
    def require_origin(request: Request, *, guest: bool) -> None:
        origins = request.headers.getlist("origin")
        fetch_sites = request.headers.getlist("sec-fetch-site")
        if (
            len(origins) != 1
            or origins[0] not in allowed_origins
            or (guest and fetch_sites and fetch_sites != ["same-origin"])
        ):
            raise ApiError(403, "origin_not_allowed", "Источник запроса не разрешён.")

    async def guard(request: Request) -> None:
        if request.method == "POST" and request.scope["path"] in GUEST_POST_PATHS:
            require_origin(request, guest=True)
            return

        token = request.cookies.get(SESSION_COOKIE)
        session = await resolve_session(token) if token else None
        if session is None:
            raise ApiError(401, "unauthenticated", "Требуется вход в систему.")

        if request.method not in ("GET", "HEAD"):
            require_origin(request, guest=False)
            tokens = request.headers.getlist("x-csrf-token")
            if (
                len(tokens) != 1
                or not tokens[0]
                or not hmac.compare_digest(
                    hashlib.sha256(tokens[0].encode()).digest(), session.csrf_token_hash
                )
            ):
                raise ApiError(403, "csrf_failed", "Проверка CSRF не пройдена.")

        request.state.session = session

    return guard

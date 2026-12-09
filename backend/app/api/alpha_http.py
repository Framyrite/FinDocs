"""Shared errors, request IDs, and logging for the Alpha HTTP API."""

import logging
import re
import secrets
import time

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("uvicorn.error.findocs")
ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
MAX_JSON_BYTES = 1024 * 1024
MAX_MULTIPART_BYTES = 51 * 1024 * 1024


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def _request_id() -> str:
    value = (time.time_ns() // 1_000_000 << 80) | secrets.randbits(80)
    return "".join(ULID_ALPHABET[(value >> shift) & 31] for shift in range(125, -1, -5))


def _error_response(
    request: Request,
    error: ApiError,
    details: dict | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": error.code,
                "message": error.message,
                "details": details or error.details or {},
                "request_id": request.state.request_id,
            }
        },
        status_code=error.status,
        headers=headers or error.headers,
    )


class BodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        is_upload = scope["method"] == "POST" and re.fullmatch(
            r"/api/v1/workspaces/[^/]+/documents", scope["path"]
        )
        limit = (
            MAX_MULTIPART_BYTES
            if is_upload and media_type == "multipart/form-data"
            else MAX_JSON_BYTES
        )
        supported = (
            not media_type
            or media_type == "application/json"
            or media_type.endswith("+json")
            or (is_upload and media_type == "multipart/form-data")
        )
        if media_type and not supported and scope["method"] in {"POST", "PUT", "PATCH"}:
            error = ApiError(415, "unsupported_media_type", "Неподдерживаемый тип запроса.")
            await _error_response(request, error)(scope, receive, send)
            return

        seen = 0
        exceeded = False
        rejected = False

        async def limited_receive() -> Message:
            nonlocal seen, exceeded
            if exceeded:
                raise ApiError(413, "payload_too_large", "Тело запроса превышает лимит.")
            event = await receive()
            seen += len(event.get("body", b""))
            if seen > limit:
                exceeded = True
                if media_type == "multipart/form-data":
                    raise MultiPartException("Тело запроса превышает лимит.")
                raise ApiError(413, "payload_too_large", "Тело запроса превышает лимит.")
            return event

        async def limited_send(event: Message) -> None:
            nonlocal rejected
            if not exceeded:
                await send(event)
            elif not rejected:
                rejected = True
                error = ApiError(413, "payload_too_large", "Тело запроса превышает лимит.")
                await _error_response(request, error)(scope, receive, send)

        try:
            await self.app(scope, limited_receive, limited_send)
        except ApiError:
            if not exceeded:
                raise
            if not rejected:
                error = ApiError(413, "payload_too_large", "Тело запроса превышает лимит.")
                await _error_response(request, error)(scope, receive, send)


def configure_alpha_http(app: FastAPI) -> None:
    app.add_middleware(BodyLimitMiddleware)

    @app.middleware("http")
    async def request_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
        path = request.scope["path"]
        if path != "/api" and not path.startswith("/api/"):
            return await call_next(request)

        request.state.request_id = _request_id()
        started = time.monotonic()
        try:
            response = await call_next(request)
        except Exception as exc:
            frame = exc.__traceback__
            while frame is not None and frame.tb_next is not None:
                frame = frame.tb_next
            logger.error(
                "request_id=%s error_type=%s location=%s:%s",
                request.state.request_id,
                type(exc).__name__,
                frame.tb_frame.f_code.co_name if frame else "unknown",
                frame.tb_lineno if frame else 0,
            )
            response = _error_response(
                request, ApiError(500, "internal_error", "Внутренняя ошибка сервера.")
            )

        response.headers["X-Request-ID"] = request.state.request_id
        response.headers.setdefault("Cache-Control", "no-store")
        route = request.scope.get("route")
        logger.info(
            "method=%s route=%s request_id=%s status=%s duration_ms=%.1f",
            request.method,
            getattr(route, "path", "<unmatched>"),
            request.state.request_id,
            response.status_code,
            (time.monotonic() - started) * 1000,
        )
        return response

    @app.exception_handler(ApiError)
    async def application_error(request: Request, exc: ApiError) -> JSONResponse:
        return _error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        scope_errors = [error for error in errors if error["type"] == "scope_empty"]
        if len(scope_errors) == 1 and all(
            error["type"] == "scope_empty"
            or (error["type"] == "none_required" and tuple(error["loc"][:2]) == ("body", "scope"))
            for error in errors
        ):
            return _error_response(request, ApiError(422, "scope_empty", scope_errors[0]["msg"]))
        fields = [
            {"path": ".".join(map(str, field["loc"])), "reason": field["type"]} for field in errors
        ]
        return _error_response(
            request,
            ApiError(422, "validation_error", "Некорректные параметры запроса."),
            {"fields": fields},
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        if not hasattr(request.state, "request_id"):
            return Response(status_code=exc.status_code, headers=exc.headers)
        code, message = {
            401: ("unauthenticated", "Требуется вход в систему."),
            403: ("forbidden", "Доступ запрещён."),
            404: ("not_found", "Ресурс не найден."),
            405: ("method_not_allowed", "Метод не поддерживается."),
            503: ("service_unavailable", "Сервис временно недоступен."),
        }.get(exc.status_code, ("http_error", "Не удалось выполнить запрос."))
        return _error_response(
            request, ApiError(exc.status_code, code, message), headers=exc.headers
        )

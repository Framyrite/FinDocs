"""Liveness and readiness for the Alpha application."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict

type CheckStatus = Literal["ok", "fail"]


@dataclass(frozen=True, slots=True)
class PersistenceHealth:
    db: CheckStatus
    migrations: CheckStatus
    storage: CheckStatus


type PersistenceProbe = Callable[[], Awaitable[PersistenceHealth]]
type LlmProbe = Callable[[], Awaitable[bool]]


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]


class ReadyChecks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    db: CheckStatus
    migrations: CheckStatus
    storage: CheckStatus
    llm: Literal["ok", "degraded"]


class ReadyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded", "fail"]
    checks: ReadyChecks


def build_health_router(check_persistence: PersistenceProbe, check_llm: LlmProbe) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["service"])

    @router.get("/health", operation_id="getHealth", openapi_extra={"security": []})
    async def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @router.get(
        "/ready",
        operation_id="getReady",
        responses={503: {"model": ReadyResponse}},
        openapi_extra={"security": []},
    )
    async def ready(response: Response) -> ReadyResponse:
        try:
            persistence = await check_persistence()
        except Exception:
            persistence = PersistenceHealth("fail", "fail", "fail")

        try:
            llm_ready = await check_llm()
        except Exception:
            llm_ready = False

        failed = "fail" in (persistence.db, persistence.migrations, persistence.storage)
        response.status_code = 503 if failed else 200
        return ReadyResponse(
            status="fail" if failed else "ok" if llm_ready else "degraded",
            checks=ReadyChecks(
                db=persistence.db,
                migrations=persistence.migrations,
                storage=persistence.storage,
                llm="ok" if llm_ready else "degraded",
            ),
        )

    return router

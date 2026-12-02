"""Entry point for the Alpha application."""

import httpx
from fastapi import APIRouter, Depends, FastAPI
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api.alpha_health import LlmProbe, PersistenceHealth, PersistenceProbe, build_health_router
from app.api.alpha_http import configure_alpha_http
from app.api.v1.security import ActiveSession, SessionResolver, build_route_guard
from app.core.alpha_config import AlphaSettings


async def unavailable_persistence() -> PersistenceHealth:
    return PersistenceHealth("fail", "fail", "fail")


async def unavailable_session(_token: str) -> ActiveSession | None:
    return None


def create_alpha_app(
    settings: AlphaSettings | None = None,
    *,
    check_persistence: PersistenceProbe = unavailable_persistence,
    check_llm: LlmProbe | None = None,
    resolve_session: SessionResolver = unavailable_session,
    routes: tuple[APIRouter, ...] = (),
    lifespan=None,
    local_legacy_guard=None,
    prerequisite_guard=None,
) -> FastAPI:
    config = AlphaSettings() if settings is None else settings
    if config.auth_mode == "legacy_single_user" and local_legacy_guard is None:
        raise ValueError("Для legacy_single_user нужна отдельная БД с проверенным маркером режима.")

    async def probe_llm() -> bool:
        if config.llm_provider == "mock":
            return True
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            response = await client.post(
                f"{str(config.ollama_base_url).rstrip('/')}/api/show",
                json={"model": config.llm_model},
            )
        if not response.is_success:
            return False
        model = response.json()
        if not isinstance(model, dict) or not isinstance(model.get("details"), dict):
            return False
        capabilities = model.get("capabilities")
        return capabilities is None or (
            isinstance(capabilities, list) and "completion" in capabilities
        )

    application = FastAPI(
        title="FinDocs API",
        version="1.0.0-draft.4",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    configure_alpha_http(application)
    if config.trusted_proxies:
        application.add_middleware(
            ProxyHeadersMiddleware,
            trusted_hosts=list(config.trusted_proxies),
        )
    application.include_router(
        build_health_router(check_persistence, check_llm if check_llm is not None else probe_llm)
    )
    guard = local_legacy_guard or build_route_guard(config.allowed_origins, resolve_session)
    dependencies = ([Depends(prerequisite_guard)] if prerequisite_guard else []) + [Depends(guard)]
    v1 = APIRouter(prefix="/api/v1", dependencies=dependencies)
    for router in routes:
        v1.include_router(router)
    application.include_router(v1)
    return application


def __getattr__(name: str):
    # Keep the health-only ASGI entry point lazy: importing the shared factory
    # must not instantiate it using another entry point’s environment.
    if name == "app":
        return create_alpha_app()
    raise AttributeError(name)

import hashlib
import re
from uuid import uuid4

import pytest
from fastapi import APIRouter, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, ValidationError

from app.alpha import create_alpha_app
from app.api.alpha_health import PersistenceHealth
from app.api.v1.security import GUEST_POST_PATHS, PUBLIC_GET_PATHS, SESSION_COOKIE, ActiveSession
from app.core.alpha_config import AlphaSettings

ORIGIN = "http://localhost:5173"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


@pytest.fixture
def client():
    router = APIRouter()
    user_id = uuid4()

    async def resolve_session(token: str) -> ActiveSession | None:
        if token == "valid":
            return ActiveSession(user_id, hashlib.sha256(b"valid-csrf").digest())
        return None

    @router.post("/auth/register")
    async def register(body: Body) -> Body:
        return body

    @router.get("/private/{item_id}")
    async def read(request: Request, item_id: int):
        return {"user_id": str(request.state.session.user_id), "item_id": item_id}

    @router.patch("/private/{item_id}")
    async def update(item_id: int, body: Body):
        return {"item_id": item_id, "name": body.name}

    @router.get("/fails")
    async def fails():
        raise RuntimeError("sensitive SQL query")

    settings = AlphaSettings(_env_file=None, llm_provider="mock")
    with TestClient(
        create_alpha_app(settings, resolve_session=resolve_session, routes=(router,))
    ) as client:
        yield client


def test_public_paths_and_unconfigured_readiness(client):
    assert {"/api/health", "/api/ready"} == PUBLIC_GET_PATHS
    assert {
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/password/set",
    } == GUEST_POST_PATHS
    health = client.get("/api/health", headers={"X-Request-ID": "spoofed"})
    assert health.json() == {"status": "ok"}
    assert health.headers["cache-control"] == "no-store"
    assert re.fullmatch("[0-7][0-9A-HJKMNP-TV-Z]{25}", health.headers["x-request-id"])
    response = client.get("/api/ready")
    assert response.status_code == 503
    assert response.json() == {
        "status": "fail",
        "checks": {"db": "fail", "migrations": "fail", "storage": "fail", "llm": "ok"},
    }
    assert response.headers["x-request-id"] != health.headers["x-request-id"]
    assert client.get("/documents").status_code == 404


@pytest.mark.parametrize(
    ("state", "llm_ready", "code", "status"),
    [
        (PersistenceHealth("ok", "ok", "ok"), True, 200, "ok"),
        (PersistenceHealth("ok", "ok", "ok"), False, 200, "degraded"),
        (PersistenceHealth("ok", "fail", "ok"), False, 503, "fail"),
        (PersistenceHealth("ok", "ok", "fail"), True, 503, "fail"),
    ],
)
def test_readiness_reports_individual_checks(state, llm_ready, code, status):
    async def persistence():
        return state

    async def llm():
        return llm_ready

    with TestClient(create_alpha_app(check_persistence=persistence, check_llm=llm)) as client:
        response = client.get("/api/ready")

    assert response.status_code == code
    assert response.json() == {
        "status": status,
        "checks": {
            "db": state.db,
            "migrations": state.migrations,
            "storage": state.storage,
            "llm": "ok" if llm_ready else "degraded",
        },
    }


def test_guest_post_requires_exact_origin_and_fetch_site(client):
    path = "/api/v1/auth/register"
    for headers in ({}, {"origin": "null"}, {"origin": ORIGIN, "sec-fetch-site": "same-site"}):
        response = client.post(path, json={"name": "Test"}, headers=headers)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "origin_not_allowed"
    assert client.post(path, json={"name": "Test"}, headers={"origin": ORIGIN}).json() == {
        "name": "Test"
    }


def test_session_and_csrf_route_classes(client):
    path = "/api/v1/private/1"
    missing = client.get(path)
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "unauthenticated"
    client.cookies.set(SESSION_COOKIE, "valid")
    assert client.get(path).json()["item_id"] == 1
    assert client.patch(path, json={"name": "Test"}).json()["error"]["code"] == "origin_not_allowed"
    assert (
        client.patch(path, json={"name": "Test"}, headers={"origin": ORIGIN}).json()["error"][
            "code"
        ]
        == "csrf_failed"
    )
    response = client.patch(
        path, json={"name": "Test"}, headers={"origin": ORIGIN, "x-csrf-token": "valid-csrf"}
    )
    assert response.json() == {"item_id": 1, "name": "Test"}


def test_validation_and_json_limit(client):
    path = "/api/v1/auth/register"
    response = client.post(
        path, json={"name": "Test", "extra": "sensitive"}, headers={"origin": ORIGIN}
    )
    assert response.status_code == 422
    assert "sensitive" not in response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["request_id"] == response.headers["x-request-id"]
    assert error["details"] == {"fields": [{"path": "body.extra", "reason": "extra_forbidden"}]}

    def chunks():
        for _ in range(3):
            yield b"x" * (512 * 1024)

    oversized = client.post(
        path, content=chunks(), headers={"origin": ORIGIN, "content-type": "application/json"}
    )
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "payload_too_large"


def test_generic_500_uses_request_id_and_excludes_internal_error(client):
    client.cookies.set(SESSION_COOKIE, "valid")
    response = client.get("/api/v1/fails")
    assert response.status_code == 500
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert "sensitive SQL" not in response.text


def test_legacy_mode_requires_storage_isolation():
    with pytest.raises(ValidationError, match="dev/test"):
        AlphaSettings(env="stand", auth_mode="legacy_single_user")

    with pytest.raises(ValueError, match="отдельная БД"):
        create_alpha_app(AlphaSettings(env="dev", auth_mode="legacy_single_user"))


@pytest.mark.parametrize(
    "override",
    [
        {"debug": True},
        {"llm_provider": "mock"},
        {"registration_mode": "open"},
        {"allowed_origins": ("http://example.test",)},
        {"cursor_secret": " "},
        {"password_blocklist": None},
    ],
)
def test_stand_rejects_unsafe_settings(tmp_path, override):
    blocklist = tmp_path / "passwords.txt"
    blocklist.write_text("test-only\n")
    valid = {
        "env": "stand",
        "llm_provider": "ollama",
        "registration_mode": "closed",
        "allowed_origins": ("https://example.test",),
        "cursor_secret": "secret-for-test",
        "password_blocklist": blocklist,
    }
    assert AlphaSettings(**valid).env == "stand"
    with pytest.raises(ValueError, match="stand"):
        AlphaSettings(**(valid | override))


def test_alpha_proxy_headers_are_used_only_for_trusted_peers():
    from fastapi import APIRouter, Request
    from fastapi.testclient import TestClient

    from app.alpha import create_alpha_app
    from app.api.v1.auth import network

    router = APIRouter()

    @router.post("/auth/login")
    async def client_network(request: Request):
        return {"network": network(request)}

    app = create_alpha_app(AlphaSettings(trusted_proxies=("192.0.2.1",)), routes=(router,))
    headers = {"origin": "http://localhost:5173", "x-forwarded-for": "198.51.100.10"}
    with TestClient(app, client=("192.0.2.1", 55000)) as trusted:
        assert trusted.post("/api/v1/auth/login", headers=headers).json() == {
            "network": "198.51.100.0/24"
        }
    with TestClient(app, client=("203.0.113.1", 55000)) as untrusted:
        assert untrusted.post("/api/v1/auth/login", headers=headers).json() == {
            "network": "203.0.113.0/24"
        }


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"details": {}, "capabilities": ["completion"]}, "ok"),
        (404, {"error": "model not found"}, "degraded"),
        (200, {"details": {}, "capabilities": ["embedding"]}, "degraded"),
        (200, [], "degraded"),
    ],
)
def test_readiness_checks_the_configured_ollama_model(monkeypatch, status, body, expected):
    import json

    import httpx

    from app.api.alpha_health import PersistenceHealth

    async def healthy_storage():
        return PersistenceHealth("ok", "ok", "ok")

    def respond(request):
        assert request.method == "POST"
        assert request.url.path == "/api/show"
        assert json.loads(request.content) == {"model": "qwen-test:4b"}
        return httpx.Response(status, json=body)

    client_class = httpx.AsyncClient

    def ollama_client(**kwargs):
        return client_class(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr("app.alpha.httpx.AsyncClient", ollama_client)
    settings = AlphaSettings(llm_provider="ollama", llm_model="qwen-test:4b")
    with TestClient(create_alpha_app(settings, check_persistence=healthy_storage)) as client:
        response = client.get("/api/ready")
    assert response.status_code == 200
    assert response.json()["status"] == expected

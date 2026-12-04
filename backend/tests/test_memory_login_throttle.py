from fastapi.testclient import TestClient

from app.alpha_dev import create_memory_app
from app.api.alpha_http import ApiError

ORIGIN = {"origin": "http://localhost:5173"}
EMAIL = "synthetic@example.test"
PASSWORD = "синтетический пароль 82"


def register(client):
    response = client.post(
        "/api/v1/auth/register",
        headers=ORIGIN,
        json={
            "email": EMAIL,
            "display_name": "Тест",
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text


def login(client, password=PASSWORD):
    return client.post(
        "/api/v1/auth/login", headers=ORIGIN, json={"email": EMAIL, "password": password}
    )


def test_successful_logins_do_not_consume_failure_budget():
    app = create_memory_app()
    with TestClient(app, base_url="https://testserver") as client:
        register(client)
        for _ in range(7):
            assert login(client).status_code == 200
        assert not app.state.auth_service.repo.login_throttle
        for _ in range(5):
            assert login(client, "wrong").status_code == 401
        blocked = login(client)
        assert blocked.status_code == 429
        assert 1 <= int(blocked.headers["retry-after"]) <= 900


def test_email_limit_delays_other_network_without_blocking(monkeypatch):
    app = create_memory_app()
    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr("app.api.v1.auth.asyncio.sleep", fake_sleep)
    for subnet in range(4):
        with TestClient(
            app, base_url="https://testserver", client=(f"192.0.{subnet}.1", 1234)
        ) as client:
            if subnet == 0:
                register(client)
            for _ in range(5):
                assert login(client, "wrong").status_code == 401
    assert delays == []
    with TestClient(app, base_url="https://testserver", client=("192.0.4.1", 1234)) as client:
        assert login(client).status_code == 200
    assert delays == [2]


def test_overload_does_not_count_as_failed_login(monkeypatch):
    app = create_memory_app()

    async def overloaded(*args):
        raise ApiError(429, "too_many_requests", "busy", headers={"Retry-After": "5"})

    monkeypatch.setattr(app.state.auth_service, "verify", overloaded)
    with TestClient(app, base_url="https://testserver") as client:
        for _ in range(6):
            response = login(client)
            assert response.status_code == 429
            assert response.headers["retry-after"] == "5"
    assert not app.state.auth_service.repo.login_throttle


def test_pair_is_checked_again_after_password_verification(monkeypatch):
    app = create_memory_app()
    service = app.state.auth_service
    original_verify = service.verify

    async def verify_while_other_attempts_fail(account, password):
        stored = await original_verify(account, password)
        for _ in range(5):
            service.repo.record_login_failure(f"{EMAIL}:local", EMAIL)
        return stored

    with TestClient(app, base_url="https://testserver") as client:
        register(client)
        monkeypatch.setattr(service, "verify", verify_while_other_attempts_fail)
        response = login(client)
        assert response.status_code == 429
        assert 1 <= int(response.headers["retry-after"]) <= 900

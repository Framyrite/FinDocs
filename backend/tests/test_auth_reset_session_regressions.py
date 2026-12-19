import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from http_peer import isolated_test_peer
from sqlalchemy import text

from app.alpha_dev import create_memory_app
from app.alpha_pg import create_postgres_app
from app.api.v1.pg_auth import PgAuth
from app.auth.alpha import Account, AuthService, MemoryAuthRepository, Session, digest
from app.core.alpha_config import AlphaSettings
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory

ORIGIN = {"origin": "http://localhost:5173"}
PASSWORD = "синтетический пароль 82"


def test_memory_oldest_session_uses_creation_and_id_tiebreak():
    repo = MemoryAuthRepository()
    service = AuthService(repo, 1, registration_open=True, max_users=10)
    account = Account("test@example.test", "Тест", "hash", b"recovery")
    repo.accounts[account.id] = account
    current = datetime.now(UTC)
    for i in reversed(range(50)):
        session = Session(
            account.id,
            b"csrf",
            None,
            id=UUID(int=i + 1),
            created=current,
            seen=current - timedelta(minutes=i),
        )
        repo.sessions[digest(str(i))] = session
    service.new_session(account, None, None)
    assert repo.sessions[digest("0")].revoked
    assert sum(session.revoked for session in repo.sessions.values()) == 1


def test_memory_invalid_token_precedes_password_validation():
    with TestClient(create_memory_app(), base_url="https://testserver") as client:
        for password in ("short", PASSWORD):
            response = client.post(
                "/api/v1/auth/password/set",
                headers=ORIGIN,
                json={"token": "invalid", "new_password": password},
            )
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "invalid_or_expired_token"


def test_postgres_reset_token_validation_precedes_password(tmp_path):
    app_dsn = os.getenv("FINDOCS_TEST_APP_DATABASE_URL")
    worker_dsn = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
    if not app_dsn or not worker_dsn:
        pytest.skip("PostgreSQL test DSNs required")
    settings = AlphaSettings(
        env="test",
        database_url=app_dsn,
        worker_database_url=worker_dsn,
        cursor_secret="ephemeral-test-cursor-secret",
        blob_dir=tmp_path,
        max_users=500,
    )
    engine = create_db_engine(worker_dsn)
    admin = PgAuth(UnitOfWorkFactory(engine, engine), settings)
    email = f"reset-{uuid4()}@example.test"
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as client:
            registration = client.post(
                "/api/v1/auth/register",
                headers=ORIGIN,
                json={"email": email, "display_name": "Тест", "password": PASSWORD},
            )
            assert registration.status_code == 201, registration.text
            token = admin.issue_recovery(email, registration.json()["recovery_code"])
            for invalid_token in ("invalid",):
                for password in ("short", PASSWORD):
                    result = client.post(
                        "/api/v1/auth/password/set",
                        headers=ORIGIN,
                        json={"token": invalid_token, "new_password": password},
                    )
                    assert result.status_code == 400
                    assert result.json()["error"]["code"] == "invalid_or_expired_token"
            weak = client.post(
                "/api/v1/auth/password/set",
                headers=ORIGIN,
                json={"token": token, "new_password": "short"},
            )
            assert weak.status_code == 422
            valid = client.post(
                "/api/v1/auth/password/set",
                headers=ORIGIN,
                json={"token": token, "new_password": "следующий надёжный пароль 43"},
            )
            assert valid.status_code == 200, valid.text
            reused = client.post(
                "/api/v1/auth/password/set",
                headers=ORIGIN,
                json={"token": token, "new_password": "short"},
            )
            assert reused.status_code == 400
            assert reused.json()["error"]["code"] == "invalid_or_expired_token"
            expired = admin.issue_recovery(email, valid.json()["recovery_code"])
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE findocs.one_time_tokens SET expires_at=now()-interval '1 second' "
                        "WHERE token_hash=:hash"
                    ),
                    {"hash": digest(expired)},
                )
            for password in ("short", PASSWORD):
                result = client.post(
                    "/api/v1/auth/password/set",
                    headers=ORIGIN,
                    json={"token": expired, "new_password": password},
                )
                assert result.status_code == 400
                assert result.json()["error"]["code"] == "invalid_or_expired_token"
    finally:
        engine.dispose()

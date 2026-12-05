import os
import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.alpha import create_alpha_app
from app.alpha_pg import create_postgres_app
from app.api.alpha_http import ApiError
from app.auth.alpha import AuthService, MemoryAuthRepository
from app.core.alpha_config import AlphaSettings
from app.legacy import legacy_guard


def test_legacy_environment_can_import_postgres_factory():
    env = os.environ | {"FINDOCS_AUTH_MODE": "legacy_single_user", "FINDOCS_ENV": "dev"}
    subprocess.run(
        [sys.executable, "-c", "from app.alpha_pg import create_postgres_app"],
        env=env,
        check=True,
        capture_output=True,
    )


def test_accounts_health_survives_database_outage(tmp_path):
    config = AlphaSettings(
        database_url="postgresql+psycopg://x:x@127.0.0.1:1/x",
        cursor_secret="secret",
        blob_dir=tmp_path,
        llm_provider="mock",
    )
    with TestClient(create_postgres_app(config)) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/ready").status_code == 503
        response = client.get("/api/v1/workspaces")
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "service_unavailable"


def test_accounts_mode_mismatch_is_fail_closed(tmp_path, monkeypatch):
    def mismatch(*_args):
        raise ValueError("different database mode")

    monkeypatch.setattr("app.alpha_pg.database_owner", mismatch)
    config = AlphaSettings(
        database_url="postgresql+psycopg://x:x@127.0.0.1:1/x",
        cursor_secret="secret",
        blob_dir=tmp_path,
        llm_provider="mock",
    )
    with TestClient(create_postgres_app(config)) as client:
        assert client.get("/api/v1/workspaces").status_code == 503


def test_worker_stops_before_touching_storage_on_mode_mismatch(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from app import worker

    config = AlphaSettings(
        worker_database_url="postgresql+psycopg://x:x@127.0.0.1:1/x",
        blob_dir=tmp_path / "blobs",
    )
    engine = Mock()
    monkeypatch.setattr(worker, "AlphaSettings", lambda: config)
    monkeypatch.setattr(worker, "create_db_engine", lambda _url: engine)
    validate = Mock(side_effect=ValueError("different database mode"))
    storage = Mock()
    monkeypatch.setattr(worker, "database_owner", validate)
    monkeypatch.setattr(worker, "LocalBlobStorage", storage)

    with pytest.raises(SystemExit, match="режим БД"):
        worker.main()

    assert validate.call_args.args[1] == config.auth_mode
    storage.assert_not_called()
    engine.dispose.assert_called_once()


@pytest.mark.parametrize(("query", "expected"), [("", "5"), ("?connect_timeout=2", "2")])
def test_database_engine_sets_connect_timeout_unless_configured(query, expected):
    from app.repositories.db import create_db_engine

    engine = create_db_engine(f"postgresql+psycopg://user:pass@127.0.0.1/test{query}")
    try:
        _, options = engine.dialect.create_connect_args(engine.url)
        assert options["connect_timeout"] == expected
    finally:
        engine.dispose()


def test_worker_retries_database_connection_at_startup(monkeypatch):
    from unittest.mock import Mock

    from sqlalchemy.exc import OperationalError

    from app import worker

    factory = Mock()
    verify = Mock(side_effect=[OperationalError(None, None, OSError("not ready")), None])
    sleep = Mock()
    monkeypatch.setattr(worker, "database_owner", verify)
    monkeypatch.setattr(worker.time, "sleep", sleep)

    worker.wait_for_database(factory, "accounts")

    assert verify.call_count == 2
    verify.assert_called_with(factory, "accounts")
    sleep.assert_called_once_with(1)


def test_document_page_accepts_cursor_for_a_long_unicode_filename():
    from datetime import UTC, datetime

    from app.api.v1.cursors import CursorBinding, CursorKey, decode_cursor, encode_cursor
    from app.api.v1.responses import DocumentPage

    binding = CursorBinding("listDocuments", uuid4(), "filter", "filename", "asc")
    initial = CursorKey("д" * 250 + ".txt", uuid4())
    current = datetime.now(UTC)
    cursor = encode_cursor(initial, binding, b"secret", now=current)

    assert len(cursor) > 512
    assert DocumentPage(items=[], total=2, next_cursor=cursor).next_cursor == cursor
    assert decode_cursor(cursor, binding, b"secret", now=current) == initial


def test_openapi_preserves_the_handlers_actual_response_schema():
    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse

    from app.api.alpha_openapi import configure_alpha_openapi

    app = FastAPI()

    @app.get("/api/v1/auth/me", operation_id="getMe", response_class=PlainTextResponse)
    def me():
        return "example"

    configure_alpha_openapi(app, accounts=True)
    response = app.openapi()["paths"]["/api/v1/auth/me"]["get"]["responses"]["200"]

    assert set(response["content"]) == {"text/plain"}


def test_worker_reports_parser_memory_failure_as_timeout(tmp_path, monkeypatch):
    from threading import Event

    from app import worker

    parser = tmp_path / "app" / "processing" / "isolated_txt.py"
    parser.parent.mkdir(parents=True)
    parser.write_text(
        "from app.processing import isolated_txt\n"
        "def exhaust_memory():\n"
        "    raise MemoryError\n"
        "isolated_txt.parse_input = exhaust_memory\n"
        "raise SystemExit(isolated_txt.main())\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(worker, "APP_ROOT", tmp_path)

    with pytest.raises(TimeoutError, match="exceeded its limits"):
        worker.parse_txt(b"test", uuid4(), Event())


def test_worker_terminates_parser_on_lease_loss(tmp_path, monkeypatch):
    from threading import Event

    from app import worker
    from app.domain.exceptions import LeaseLost

    parser = tmp_path / "app" / "processing" / "isolated_txt.py"
    parser.parent.mkdir(parents=True)
    parser.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(worker, "APP_ROOT", tmp_path)
    real_popen = subprocess.Popen
    lost = Event()
    children = []

    def launch(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        children.append(child)
        communicate = child.communicate

        def observe_timeout(*args, **kwargs):
            try:
                return communicate(*args, **kwargs)
            except subprocess.TimeoutExpired:
                lost.set()
                raise

        monkeypatch.setattr(child, "communicate", observe_timeout)
        return child

    monkeypatch.setattr(worker.subprocess, "Popen", launch)

    with pytest.raises(LeaseLost):
        worker.parse_txt(b"test", uuid4(), lost)

    assert children[0].returncode is not None


def test_legacy_host_and_peer_must_both_be_local():
    router = APIRouter()

    @router.get("/check")
    def check():
        return {"ok": True}

    app = create_alpha_app(
        AlphaSettings(auth_mode="legacy_single_user"),
        local_legacy_guard=legacy_guard(uuid4(), ()),
        routes=(router,),
    )
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1234)) as client:
        assert client.get("/api/v1/check").status_code == 200
        assert client.get("/api/v1/check", headers={"host": "example.org"}).status_code == 403
    with TestClient(app, base_url="http://localhost", client=("192.0.2.1", 1234)) as client:
        assert client.get("/api/v1/check").status_code == 403


@pytest.mark.parametrize(
    ("password", "reason"),
    [
        ("short", "too_short"),
        ("x" * 129, "too_long"),
        ("userexample-random-long", "contains_personal_data"),
        ("123456789012345", "compromised"),
    ],
)
def test_password_reason_matches_contract(password, reason):
    auth = AuthService(MemoryAuthRepository(), 1, registration_open=True, max_users=10)
    with pytest.raises(ApiError) as error:
        auth.validate_password(password, "userexample@example.com")
    assert error.value.details == {"reason": reason}


def test_history_prioritizes_latest_turn_when_budget_is_limited():
    from types import SimpleNamespace

    from app.services.chat_generation import select_recent_history

    old = SimpleNamespace(question="old " + "x" * 800, answer="old answer", context_document_ids=())
    new = SimpleNamespace(question="new " + "y" * 800, answer="new answer", context_document_ids=())
    selected = select_recent_history((old, new), set())
    assert len(selected) == 1
    assert selected[0][0].question == new.question


def test_source_context_uses_adjacent_original_run_blocks():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.repositories.chats import PgChatRepository

    connection = Mock()
    repository = PgChatRepository(connection)
    source = SimpleNamespace(block_id=uuid4(), run_id=uuid4(), document_id=uuid4())
    connection.execute.return_value.one_or_none.return_value = SimpleNamespace(
        before="a" * 1600, after="b" * 1600
    )
    assert repository.source_context(source) == {"before": "a" * 1500, "after": "b" * 1500}
    connection.execute.return_value.one_or_none.return_value = None
    assert repository.source_context(source) is None


def test_legacy_health_survives_database_outage(tmp_path):
    config = AlphaSettings(
        auth_mode="legacy_single_user",
        database_url="postgresql+psycopg://x:x@127.0.0.1:1/x",
        cursor_secret="secret",
        blob_dir=tmp_path,
        llm_provider="mock",
    )
    with TestClient(
        create_postgres_app(config), base_url="http://localhost", client=("127.0.0.1", 1234)
    ) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/ready").status_code == 503
        assert client.get("/api/v1/workspaces").status_code == 503
        assert client.get("/api/v1/workspaces", headers={"host": "example.org"}).status_code == 403

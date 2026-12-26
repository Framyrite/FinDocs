"""Opt-in real restic/postgres exercise in a disposable local cluster."""

import os
import secrets
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from app.admin.journal import Journal
from app.admin.recovery import backup, command, paused, read_manifest, replay, restore, verify
from app.alpha_pg import create_postgres_app
from app.core.alpha_config import AlphaSettings
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker


@pytest.mark.skipif(
    os.getenv("FINDOCS_RESTIC_DRILL") != "1", reason="requires disposable DB and restic"
)
def test_pair(tmp_path, monkeypatch):
    for k in (
        "RESTIC_PASSWORD",
        "RESTIC_PASSWORD_FILE",
        "RESTIC_PASSWORD_COMMAND",
        "RESTIC_REPOSITORY_FILE",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("RESTIC_PASSWORD", secrets.token_urlsafe())
    monkeypatch.setenv("RESTIC_REPOSITORY", str(tmp_path / "restic"))
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    command("restic", "init")
    journal = Journal(tmp_path, secrets.token_bytes(32))
    url = os.environ["FINDOCS_TEST_WORKER_DATABASE_URL"]
    app_url = os.environ["FINDOCS_TEST_APP_DATABASE_URL"]
    engine = create_db_engine(url)
    factory = UnitOfWorkFactory(engine, engine)
    cfg = AlphaSettings(
        _env_file=None,
        env="test",
        database_url=app_url,
        cursor_secret="ephemeral-test-secret",
        blob_dir=tmp_path / "blobs",
    )
    worker = Worker(factory, LocalBlobStorage(cfg.blob_dir), cfg)
    origin = {"origin": "http://localhost:5173"}
    login = {"email": f"{uuid4()}@example.test", "password": "синтетический пароль 82"}
    with TestClient(create_postgres_app(cfg), base_url="https://testserver", headers=origin) as c:
        account = c.post("/api/v1/auth/register", json=login | {"display_name": "Тест"}).json()
        c.headers["x-csrf-token"] = account["csrf_token"]
        ws = "/api/v1/workspaces/" + account["personal_workspace_id"]
        docs = ws + "/documents"

        def upload():
            response = c.post(
                docs, files={"file": (f"{uuid4()}.txt", "Ставка налога составляет 7%.".encode())}
            )
            assert response.status_code == 202 and worker.run_one()
            return response.json()["id"]

        keep, deleted, overlap = upload(), upload(), upload()

        def during_dump(*args, **kwargs):
            if args[0] == "pg_dump":
                with pytest.raises(RuntimeError, match="already paused"), paused(factory):
                    pytest.fail("second backup admitted")
                assert c.delete(docs + "/" + overlap).is_success
                upload()
            return command(*args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr("app.admin.recovery.command", during_dump)
            name = backup(factory, url, cfg.blob_dir, journal, "test")
        assert c.delete(docs + "/" + deleted).is_success
        with journal.lock(), paused(factory) as (rec, pause):
            journal.checkpoint(factory, rec, pause)
    start = time.monotonic()
    target = "findocs_restore_" + uuid4().hex[:12]
    dest = make_url(url).set(database=target)
    root = tmp_path / "restored"
    data = read_manifest(journal, name, "test")
    restore(journal, data, dest, root, target)
    restored = create_db_engine(dest)
    f = UnitOfWorkFactory(restored, restored)
    with pytest.raises(ValueError, match="restore target"):
        replay(factory, journal, data, root, open_service=True)
    assert (root / "restore_in_progress").is_file()
    cfg = AlphaSettings(
        _env_file=None,
        env="test",
        database_url=make_url(app_url).set(database=target).render_as_string(hide_password=False),
        blob_dir=root,
        cursor_secret="ephemeral-test-secret",
    )
    with TestClient(create_postgres_app(cfg), base_url="https://testserver", headers=origin) as c:
        assert c.get("/api/ready").status_code == 503 and c.get(docs).status_code == 503
        assert replay(f, journal, data, root)["applied"] >= 2
        assert replay(f, journal, data, root)["applied"] == 0
        with f.begin_service() as u:
            original = next(ref for ref in u.recovery.storage_refs() if ref.kind == "original")
        path = root / original.key
        good = path.read_bytes()
        path.write_bytes(b"corrupt")
        with pytest.raises(RuntimeError, match="verification failed"):
            replay(f, journal, data, root, open_service=True)
        assert c.get("/api/ready").status_code == 503
        path.write_bytes(good)
        assert verify(f, root)["errors"] == []
        replay(f, journal, data, root, open_service=True)
        assert c.get("/api/ready").status_code == 200
        print("RTO seconds", round(time.monotonic() - start, 3))
        c.headers["x-csrf-token"] = c.post("/api/v1/auth/login", json=login).json()["csrf_token"]
        assert {d["id"] for d in c.get(docs).json()["items"]} == {keep}
        assert c.get(docs + "/" + deleted).status_code == 404
        assert c.get(docs + "/" + overlap).status_code == 404
        chat = c.post(ws + "/chats", json={}).json()["id"]
        answer = c.post(
            ws + "/chats/" + chat + "/messages",
            json={
                "question": "Какова ставка налога?",
                "scope": {"type": "workspace"},
                "use_history": False,
                "client_message_id": str(uuid4()),
            },
        )
        assert answer.json()["assistant_message"]["sources"][0]["document_id"] == keep
    restored.dispose()
    engine.dispose()

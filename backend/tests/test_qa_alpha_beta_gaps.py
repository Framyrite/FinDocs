from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from random import randint
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.alpha_pg import create_postgres_app
from app.core.alpha_config import AlphaSettings
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker

APP_DSN = os.environ.get(
    "FINDOCS_TEST_APP_DATABASE_URL",
    "postgresql+psycopg://findocs_app:findocs_app_dev@127.0.0.1:5432/findocs",
)
WORKER_DSN = os.environ.get(
    "FINDOCS_TEST_WORKER_DATABASE_URL",
    "postgresql+psycopg://findocs_worker:findocs_worker_dev@127.0.0.1:5432/findocs",
)

pytestmark = pytest.mark.skipif(
    os.environ.get("FINDOCS_REQUIRE_DB_TESTS") != "1",
    reason="PostgreSQL QA tests require FINDOCS_REQUIRE_DB_TESTS=1",
)

_ORIGIN = {"origin": "http://localhost:5173"}
_PASSWORD = "синтетический пароль 82"


def _unique_peer() -> tuple[str, int]:
    return (f"127.{randint(1, 200)}.{randint(1, 200)}.{randint(1, 200)}", 50000)


def _settings(tmp_path: Path) -> AlphaSettings:
    return AlphaSettings(
        env="test",
        database_url=APP_DSN,
        worker_database_url=WORKER_DSN,
        cursor_secret="ephemeral-qa-cursor-secret",
        blob_dir=tmp_path / "blobs",
        min_free_disk_gb=0,
        max_users=500,
    )


def _register(client: TestClient, prefix: str) -> tuple[dict, dict[str, str]]:
    resp = client.post(
        "/api/v1/auth/register",
        headers=_ORIGIN,
        json={
            "email": f"{prefix}-{uuid4()}@example.test",
            "display_name": prefix,
            "password": _PASSWORD,
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data, _ORIGIN | {"x-csrf-token": data["csrf_token"]}


def test_direct_rls_without_context_and_pool_isolation(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_postgres_app(settings)
    with TestClient(app, base_url="https://testserver", client=_unique_peer()) as http:
        account, headers = _register(http, "rls-owner")
        ws_id = account["personal_workspace_id"]
        doc = http.post(
            f"/api/v1/workspaces/{ws_id}/documents",
            headers=headers,
            files={"file": ("secret.txt", "Конфиденциальный текст".encode())},
        )
        assert doc.status_code == 202, doc.text
        chat = http.post(
            f"/api/v1/workspaces/{ws_id}/chats", headers=headers, json={"title": "Rls"}
        )
        assert chat.status_code == 201, chat.text

    pool_engine = create_db_engine(APP_DSN, pool_size=1, max_overflow=0)
    try:
        with pool_engine.connect() as conn:
            for table in ("workspaces", "documents", "chats", "chat_messages"):
                count = conn.execute(text(f"SELECT count(*) FROM findocs.{table}")).scalar_one()
                assert count == 0, f"RLS leaked rows from {table} without user context"

        with UnitOfWorkFactory(pool_engine).begin(UUID(account["user"]["id"])) as uow:
            assert (
                uow.conn.execute(text("SELECT findocs.app_current_user_id()")).scalar_one()
                is not None
            )
            assert (
                uow.conn.execute(text("SELECT count(*) FROM findocs.workspaces")).scalar_one() >= 1
            )

        # Next checkout from the same single-connection pool must have clean RLS context
        with pool_engine.connect() as conn2:
            assert conn2.execute(text("SELECT findocs.app_current_user_id()")).scalar_one() is None
            assert conn2.execute(text("SELECT count(*) FROM findocs.workspaces")).scalar_one() == 0
    finally:
        pool_engine.dispose()


def test_rbac_four_roles_matrix_on_shared_workspace(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_postgres_app(settings)
    with (
        TestClient(app, base_url="https://testserver", client=_unique_peer()) as owner_c,
        TestClient(app, base_url="https://testserver", client=_unique_peer()) as editor_c,
        TestClient(app, base_url="https://testserver", client=_unique_peer()) as viewer_c,
        TestClient(app, base_url="https://testserver", client=_unique_peer()) as stranger_c,
    ):
        _, owner_h = _register(owner_c, "owner")
        editor_acc, editor_h = _register(editor_c, "editor")
        viewer_acc, viewer_h = _register(viewer_c, "viewer")
        _, stranger_h = _register(stranger_c, "stranger")

        ws = owner_c.post("/api/v1/workspaces", headers=owner_h, json={"name": "RBAC Shared"})
        assert ws.status_code == 201, ws.text
        ws_id = ws.json()["id"]
        ws_url = f"/api/v1/workspaces/{ws_id}"

        def invite_and_accept(client: TestClient, headers: dict[str, str], role: str) -> None:
            inv = owner_c.post(f"{ws_url}/invitations", headers=owner_h, json={"role": role})
            assert inv.status_code == 201, inv.text
            token = inv.json()["invite_url"].split("#token=")[-1]
            acc = client.post("/api/v1/invitations/accept", headers=headers, json={"token": token})
            assert acc.status_code == 200, acc.text

        invite_and_accept(editor_c, editor_h, "editor")
        invite_and_accept(viewer_c, viewer_h, "viewer")

        # Stranger gets 404 (not 403) to avoid resource existence disclosure
        for method, path, kwargs in (
            ("get", ws_url, {}),
            ("get", f"{ws_url}/documents", {}),
            ("get", f"{ws_url}/folders", {}),
            ("get", f"{ws_url}/members", {}),
            ("post", f"{ws_url}/folders", {"headers": stranger_h, "json": {"name": "X"}}),
        ):
            assert getattr(stranger_c, method)(path, **kwargs).status_code == 404

        # Viewer: read allowed, mutations denied with 403
        assert viewer_c.get(ws_url).status_code == 200
        assert (
            viewer_c.post(
                f"{ws_url}/documents",
                headers=viewer_h,
                files={"file": ("v.txt", b"hello")},
            ).status_code
            == 403
        )
        assert (
            viewer_c.post(f"{ws_url}/folders", headers=viewer_h, json={"name": "V"}).status_code
            == 403
        )
        assert (
            viewer_c.post(
                f"{ws_url}/invitations", headers=viewer_h, json={"role": "viewer"}
            ).status_code
            == 403
        )
        assert (
            viewer_c.patch(
                ws_url, headers=viewer_h, json={"version": 1, "name": "Hacked"}
            ).status_code
            == 403
        )

        # Editor: document upload & folder create allowed, admin actions denied with 403
        assert (
            editor_c.post(
                f"{ws_url}/documents",
                headers=editor_h,
                files={"file": ("e.txt", b"editor content")},
            ).status_code
            == 202
        )
        assert (
            editor_c.post(f"{ws_url}/folders", headers=editor_h, json={"name": "E"}).status_code
            == 201
        )
        assert (
            editor_c.post(
                f"{ws_url}/invitations", headers=editor_h, json={"role": "viewer"}
            ).status_code
            == 403
        )
        assert (
            editor_c.patch(
                f"{ws_url}/members/{viewer_acc['user']['id']}",
                headers=editor_h,
                json={"role": "editor"},
            ).status_code
            == 403
        )
        assert (
            editor_c.delete(
                f"{ws_url}/members/{viewer_acc['user']['id']}", headers=editor_h
            ).status_code
            == 403
        )
        assert (
            editor_c.patch(
                ws_url, headers=editor_h, json={"version": 1, "status": "archived"}
            ).status_code
            == 403
        )
        assert editor_acc["user"]["id"] != viewer_acc["user"]["id"]


def test_concurrent_folder_version_conflict_and_range_boundaries(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    app = create_postgres_app(settings)
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
    try:
        with TestClient(app, base_url="https://testserver", client=_unique_peer()) as http:
            account, headers = _register(http, "race")
            ws_id = account["personal_workspace_id"]

            folder = http.post(
                f"/api/v1/workspaces/{ws_id}/folders", headers=headers, json={"name": "Race"}
            )
            assert folder.status_code == 201, folder.text
            folder_url = f"/api/v1/workspaces/{ws_id}/folders/{folder.json()['id']}"

            barrier = Barrier(2)

            def rename(new_name: str) -> int:
                barrier.wait(timeout=5)
                resp = http.patch(
                    folder_url, headers=headers, json={"version": 1, "name": new_name}
                )
                return resp.status_code

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(rename, "Name A")
                f2 = pool.submit(rename, "Name B")
                statuses = sorted([f1.result(timeout=5), f2.result(timeout=5)])
            assert statuses == [200, 409]

            # Path traversal filename must be rejected with 422
            bad_upload = http.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                headers=headers,
                files={"file": ("../../escape.txt", b"0123456789")},
            )
            assert bad_upload.status_code == 422, bad_upload.text

            upload = http.post(
                f"/api/v1/workspaces/{ws_id}/documents",
                headers=headers,
                files={"file": ("range.txt", b"0123456789")},
            )
            assert upload.status_code == 202, upload.text
            doc_id = upload.json()["id"]
            doc_url = f"/api/v1/workspaces/{ws_id}/documents/{doc_id}"
            with engine.begin() as conn:
                conn.execute(
                    text("DELETE FROM findocs.jobs WHERE document_id IS DISTINCT FROM :doc_id"),
                    {"doc_id": UUID(doc_id)},
                )
            for _ in range(10):
                worker.run_one()
                if http.get(doc_url).json()["status"] == "ready":
                    break

            r_ok = http.get(f"{doc_url}/original", headers={"Range": "bytes=2-5"})
            assert r_ok.status_code == 206 and r_ok.content == b"2345"
            r_oob = http.get(f"{doc_url}/original", headers={"Range": "bytes=50-60"})
            assert r_oob.status_code == 416
            assert r_oob.headers["Content-Range"] == "bytes */10"
    finally:
        engine.dispose()

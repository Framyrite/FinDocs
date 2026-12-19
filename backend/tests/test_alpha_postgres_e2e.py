"""Cross-layer Alpha regression with real RLS, blobs, and worker fencing."""

import asyncio
import errno
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from app.alpha_pg import create_postgres_app
from app.api.v1.auth import CSRF_COOKIE
from app.api.v1.pg_auth import PgAuth
from app.api.v1.security import SESSION_COOKIE
from app.auth.alpha import digest
from app.core.alpha_config import AlphaSettings
from app.domain.blobs import BlobKey
from app.domain.exceptions import NotFound
from app.legacy import database_probe_transaction
from app.llm.errors import LLMUnavailable
from app.llm.mock import MockLLM
from app.repositories import blobs
from app.repositories.blobs import LocalBlobStorage
from app.repositories.chats import PgChatRepository
from app.repositories.db import create_db_engine
from app.repositories.gc import BlobGarbageCollector
from app.repositories.uow import UnitOfWorkFactory
from app.worker import Worker

APP_DSN = os.getenv("FINDOCS_TEST_APP_DATABASE_URL")
WORKER_DSN = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not APP_DSN or not WORKER_DSN, reason="PostgreSQL test DSNs required"
)


def isolated_test_peer():
    value = uuid4().int
    return (f"10.{value % 256}.{(value // 256) % 256}.1", 55000)


def assert_contract_response(response, method, path):
    contract_path = Path(__file__).resolve().parents[2] / "docs/mvp2.0/openapi.yaml"
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    uri = "https://findocs.test/openapi.yaml"
    registry = Registry().with_resource(uri, DRAFT202012.create_resource(contract))
    pointer = path.replace("~", "~0").replace("/", "~1")
    ref = f"{uri}#/paths/{pointer}/{method}/responses/{response.status_code}"
    response_contract = registry.resolver().lookup(ref).contents
    if "$ref" in response_contract:
        ref = uri + response_contract["$ref"]
        response_contract = registry.resolver().lookup(ref).contents
    if "application/json" in response_contract.get("content", {}):
        Draft202012Validator(
            {"$ref": ref + "/content/application~1json/schema"},
            registry=registry,
        ).validate(response.json())


@pytest.mark.usefixtures("isolated_worker_queue")
def test_postgres_alpha_vertical(tmp_path, monkeypatch):
    password = "синтетический пароль 82"
    origin = {"origin": "http://localhost:5173"}
    settings = AlphaSettings(
        env="test",
        database_url=APP_DSN,
        worker_database_url=WORKER_DSN,
        cursor_secret="ephemeral-test-cursor-secret",
        blob_dir=tmp_path / "blobs",
        max_users=500,
    )
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
    email = f"alpha-{uuid4()}@example.test"

    started, release, unavailable = Event(), Event(), Event()
    t1_entered, release_t1, repeat_at_lock = Event(), Event(), Event()
    original_begin = PgChatRepository.begin_generation

    def hold_first_begin(repo, *args, **kwargs):
        if not t1_entered.is_set():
            t1_entered.set()
            assert release_t1.wait(5)
        return original_begin(repo, *args, **kwargs)

    monkeypatch.setattr(PgChatRepository, "begin_generation", hold_first_begin)

    def observe_replay_lock(_conn, _cursor, statement, _params, _ctx, _many):
        if (
            t1_entered.is_set()
            and not release_t1.is_set()
            and "SELECT id FROM findocs.chats" in statement
            and "FOR UPDATE" in statement
        ):
            repeat_at_lock.set()

    event.listen(Engine, "before_cursor_execute", observe_replay_lock)

    class HeldLLM:
        def generate(self, request):
            started.set()
            assert release.wait(15)
            if unavailable.is_set():
                raise LLMUnavailable("test LLM temporarily unavailable")
            return MockLLM().generate(request)

    def client(llm=None):
        return TestClient(
            create_postgres_app(settings, llm=llm),
            base_url="https://testserver",
            client=isolated_test_peer(),
        )

    try:
        with client(HeldLLM()) as http, client() as another:
            seen_operations = set()

            def checked(response, method, path, status=200):
                assert response.status_code == status, response.text
                assert_contract_response(response, method, path)
                seen_operations.add((method, path))
                return response

            checked(http.get("/api/health"), "get", "/health")
            ready = http.get("/api/ready")
            assert ready.status_code == 200, ready.text
            checked(ready, "get", "/ready")
            for index, browser in enumerate((http, another)):
                response = browser.post(
                    "/api/v1/auth/register",
                    headers=origin,
                    json={
                        "email": email if index == 0 else f"alpha-{uuid4()}@example.test",
                        "display_name": "Тест",
                        "password": password,
                    },
                )
                assert response.status_code == 201, response.text
                checked(response, "post", "/v1/auth/register", 201)
                if index == 0:
                    account = response.json()
            workspace = f"/api/v1/workspaces/{account['personal_workspace_id']}"
            headers = origin | {"x-csrf-token": account["csrf_token"]}
            checked(http.get("/api/v1/auth/me"), "get", "/v1/auth/me")
            checked(http.get("/api/v1/workspaces"), "get", "/v1/workspaces")
            checked(http.get(workspace), "get", "/v1/workspaces/{workspace_id}")
            checked(
                http.patch("/api/v1/users/me", headers=headers, json={"display_name": "Автор"}),
                "patch",
                "/v1/users/me",
            )
            sessions = checked(http.get("/api/v1/auth/sessions"), "get", "/v1/auth/sessions").json()
            assert len(sessions["items"]) == 1 and sessions["items"][0]["current"]
            foreign = another.get(workspace)
            assert foreign.status_code == 404
            csrf_only = {"cookie": f"{SESSION_COOKIE}={http.cookies.get(SESSION_COOKIE)}"}
            missing_csrf = checked(
                http.get("/api/v1/auth/me", headers=csrf_only), "get", "/v1/auth/me", 403
            )
            assert missing_csrf.json()["error"]["code"] == "csrf_failed"
            assert http.cookies.get(CSRF_COOKIE) == account["csrf_token"]
            with engine.connect() as conn:
                audit = dict(
                    conn.execute(
                        text("""
                            SELECT request_id, meta FROM findocs.audit_events
                            WHERE action='access.denied' AND outcome='denied'
                              AND request_id IN (:foreign, :csrf)
                        """),
                        {
                            "foreign": foreign.headers["X-Request-ID"],
                            "csrf": missing_csrf.headers["X-Request-ID"],
                        },
                    ).all()
                )
            assert audit == {
                foreign.headers["X-Request-ID"]: {"action": "getWorkspace", "status": 404},
                missing_csrf.headers["X-Request-ID"]: {"action": "getMe", "status": 403},
            }
            shared = checked(
                http.post("/api/v1/workspaces", headers=headers, json={"name": "Команда"}),
                "post",
                "/v1/workspaces",
                201,
            ).json()
            shared_url = f"/api/v1/workspaces/{shared['id']}"
            assert shared["kind"] == "shared" and shared["my_role"] == "owner"
            assert another.get(shared_url).status_code == 404
            assert shared["id"] in {
                item["id"] for item in http.get("/api/v1/workspaces").json()["items"]
            }
            archived = checked(
                http.post(shared_url + "/archive", headers=headers, json={"version": 1}),
                "post",
                "/v1/workspaces/{workspace_id}/archive",
            ).json()
            assert archived["status"] == "archived"
            assert http.get(shared_url + "/documents").status_code == 200
            assert http.post(shared_url + "/chats", headers=headers, json={}).status_code == 409
            opened = checked(
                http.post(shared_url + "/unarchive", headers=headers, json={"version": 2}),
                "post",
                "/v1/workspaces/{workspace_id}/unarchive",
            ).json()
            assert opened["status"] == "active" and opened["version"] == 3
            renamed = checked(
                http.patch(shared_url, headers=headers, json={"version": 3, "name": "Проект"}),
                "patch",
                "/v1/workspaces/{workspace_id}",
            ).json()
            assert renamed["name"] == "Проект" and renamed["version"] == 4
            invite_url = shared_url + "/invitations"
            invitation = checked(
                http.post(invite_url, headers=headers, json={"role": "viewer"}),
                "post",
                "/v1/workspaces/{workspace_id}/invitations",
                201,
            ).json()
            token = invitation["invite_url"].split("#token=", 1)[1]
            listed = checked(
                http.get(invite_url), "get", "/v1/workspaces/{workspace_id}/invitations"
            ).json()
            assert [item["id"] for item in listed["items"]] == [invitation["id"]]
            assert token not in str(listed)
            member_headers = origin | {"x-csrf-token": another.cookies.get(CSRF_COOKIE)}
            checked(
                another.post(
                    "/api/v1/invitations/lookup", headers=member_headers, json={"token": token}
                ),
                "post",
                "/v1/invitations/lookup",
            )
            accepted = checked(
                another.post(
                    "/api/v1/invitations/accept", headers=member_headers, json={"token": token}
                ),
                "post",
                "/v1/invitations/accept",
            ).json()
            assert accepted["my_role"] == "viewer"
            assert accepted["member_count"] == 2
            assert another.get(invite_url).status_code == 403
            assert (
                another.post(
                    shared_url + "/documents",
                    headers=member_headers,
                    files={"file": ("viewer.txt", b"test")},
                ).status_code
                == 403
            )
            assert (
                another.post(
                    "/api/v1/invitations/accept", headers=member_headers, json={"token": token}
                ).status_code
                == 404
            )
            folders = shared_url + "/folders"

            def new_folder(name, parent=None):
                return checked(
                    http.post(folders, headers=headers, json={"name": name, "parent_id": parent}),
                    "post",
                    "/v1/workspaces/{workspace_id}/folders",
                    201,
                ).json()

            root = new_folder("Корень")
            branch = new_folder("Ветка")
            child = new_folder("Дочерняя", branch["id"])
            branch_url = f"{folders}/{branch['id']}"
            child_url = f"{folders}/{child['id']}"
            moved = checked(
                http.patch(
                    branch_url, headers=headers, json={"version": 1, "parent_id": root["id"]}
                ),
                "patch",
                "/v1/workspaces/{workspace_id}/folders/{folder_id}",
            ).json()
            assert moved["depth"] == 2
            tree = checked(
                another.get(folders), "get", "/v1/workspaces/{workspace_id}/folders"
            ).json()["items"]
            assert [(item["depth"], item["version"]) for item in tree] == [(1, 1), (2, 2), (3, 2)]
            cycle = http.patch(
                f"{folders}/{root['id']}",
                headers=headers,
                json={"version": 1, "parent_id": child["id"]},
            )
            assert cycle.status_code == 409 and cycle.json()["error"]["code"] == "folder_cycle"
            stale = http.patch(branch_url, headers=headers, json={"version": 1, "name": "Устарело"})
            assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
            nonempty = http.delete(branch_url, headers=headers)
            assert nonempty.status_code == 409
            assert nonempty.json()["error"]["details"] == {"subfolders": 1, "documents": 0}
            denied_folder = another.post(
                folders, headers=member_headers, json={"name": "Запрещено"}
            )
            assert denied_folder.status_code == 403
            assert denied_folder.json()["error"]["details"] == {"required_role": "editor"}
            too_deep = http.post(
                folders, headers=headers, json={"name": "Лишняя", "parent_id": child["id"]}
            )
            assert too_deep.status_code == 409
            assert too_deep.json()["error"]["details"] == {"max_depth": 3}
            checked(
                http.delete(child_url, headers=headers),
                "delete",
                "/v1/workspaces/{workspace_id}/folders/{folder_id}",
                204,
            )
            members = shared_url + "/members"
            roster = checked(
                http.get(members), "get", "/v1/workspaces/{workspace_id}/members"
            ).json()["items"]
            invited_user = roster[1]["user"]["id"]
            owner_id = account["user"]["id"]
            owner_role = http.patch(
                f"{members}/{owner_id}", headers=headers, json={"role": "viewer"}
            )
            assert owner_role.status_code == 409
            assert owner_role.json()["error"]["code"] == "cannot_change_owner_role"
            owner_removal = http.delete(f"{members}/{owner_id}", headers=headers)
            assert owner_removal.status_code == 409
            assert owner_removal.json()["error"]["code"] == "cannot_remove_owner"
            owner_leave = http.post(shared_url + "/leave", headers=headers)
            assert owner_leave.status_code == 409
            assert owner_leave.json()["error"]["code"] == "ownership_transfer_required"
            promoted = checked(
                http.patch(f"{members}/{invited_user}", headers=headers, json={"role": "editor"}),
                "patch",
                "/v1/workspaces/{workspace_id}/members/{user_id}",
            ).json()
            assert promoted["role"] == "editor"
            moved_owner = checked(
                http.post(
                    shared_url + "/transfer-ownership",
                    headers=headers,
                    json={"version": 4, "new_owner_id": invited_user, "password": password},
                ),
                "post",
                "/v1/workspaces/{workspace_id}/transfer-ownership",
            ).json()
            assert moved_owner["my_role"] == "editor"
            assert another.get(shared_url).json()["my_role"] == "owner"
            private_chat = http.post(shared_url + "/chats", headers=headers, json={})
            assert private_chat.status_code == 201
            checked(
                http.post(shared_url + "/leave", headers=headers),
                "post",
                "/v1/workspaces/{workspace_id}/leave",
                204,
            )
            assert http.get(shared_url).status_code == 404
            with engine.connect() as conn:
                assert (
                    conn.execute(
                        text("SELECT id FROM findocs.chats WHERE id=:id"),
                        {"id": private_chat.json()["id"]},
                    ).first()
                    is None
                )

            owns_shared = another.request(
                "DELETE",
                "/api/v1/users/me",
                headers=member_headers,
                json={"password": password},
            )
            assert owns_shared.status_code == 409
            assert owns_shared.json()["error"]["details"]["workspace_ids"] == [shared["id"]]

            def schedule_shared(version):
                return another.request(
                    "DELETE",
                    shared_url,
                    headers=member_headers,
                    json={"version": version, "confirm_name": "Проект"},
                )

            pending = checked(
                schedule_shared(5), "delete", "/v1/workspaces/{workspace_id}", 202
            ).json()
            assert pending["status"] == "pending_deletion"
            with engine.connect() as conn:
                assert (
                    conn.execute(
                        text(
                            "SELECT max_attempts FROM findocs.jobs WHERE workspace_id=:ws "
                            "AND kind='purge_workspace' AND status='queued'"
                        ),
                        {"ws": shared["id"]},
                    ).scalar_one()
                    == 5
                )
            assert another.get(shared_url + "/documents").status_code == 404
            restored = checked(
                another.post(
                    shared_url + "/restore",
                    headers=member_headers,
                    json={"version": pending["version"]},
                ),
                "post",
                "/v1/workspaces/{workspace_id}/restore",
            ).json()
            assert restored["status"] == "active"
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE findocs.jobs SET run_after=now() WHERE workspace_id=:ws"),
                    {"ws": shared["id"]},
                )
            assert worker.run_one()
            assert another.get(shared_url).status_code == 200
            assert schedule_shared(restored["version"]).status_code == 202
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE findocs.workspaces SET delete_after=now() WHERE id=:ws"),
                    {"ws": shared["id"]},
                )
                conn.execute(
                    text("UPDATE findocs.jobs SET run_after=now() WHERE workspace_id=:ws"),
                    {"ws": shared["id"]},
                )
            for _ in range(50):
                if another.get(shared_url).status_code == 404:
                    break
                assert worker.run_one()
            assert another.get(shared_url).status_code == 404
            with engine.connect() as conn:
                entries = conn.execute(
                    text("""
                        SELECT action, entity_version, details
                        FROM findocs.deletion_journal
                        WHERE entity_type='workspace' AND entity_id=:ws ORDER BY id
                    """),
                    {"ws": shared["id"]},
                ).all()
                assert [(row.action, row.entity_version) for row in entries] == [
                    ("pending_deletion", 6),
                    ("restored", 7),
                    ("pending_deletion", 8),
                    ("purged", 9),
                ]
                assert entries[0].details["delete_after"]
            member_session = another.cookies.get(SESSION_COOKIE)
            checked(
                another.request(
                    "DELETE",
                    "/api/v1/users/me",
                    headers=member_headers,
                    json={"password": password},
                ),
                "delete",
                "/v1/users/me",
                204,
            )
            assert (
                another.get(
                    "/api/v1/auth/me", headers={"cookie": f"{SESSION_COOKIE}={member_session}"}
                ).status_code
                == 401
            )
            for _ in range(50):
                with engine.connect() as conn:
                    personal_exists = conn.execute(
                        text("SELECT 1 FROM findocs.workspaces WHERE personal_owner_id=:uid"),
                        {"uid": invited_user},
                    ).first()
                if personal_exists is None:
                    break
                assert worker.run_one()
            with engine.connect() as conn:
                deleted = conn.execute(
                    text("SELECT status, email FROM findocs.users WHERE id=:uid"),
                    {"uid": invited_user},
                ).one()
                assert deleted.status == "deleted"
                assert deleted.email == f"deleted+{invited_user}@invalid"
                assert (
                    conn.execute(
                        text("SELECT 1 FROM findocs.workspaces WHERE personal_owner_id=:uid"),
                        {"uid": invited_user},
                    ).first()
                    is None
                )
            documents = workspace + "/documents"
            doc_pattern = "/v1/workspaces/{workspace_id}/documents"
            for payload, expected in ((b"", "empty_file"), (b"text\x00", "validation_error")):
                invalid = http.post(
                    documents, headers=headers, files={"file": ("sample.txt", payload)}
                )
                checked(invalid, "post", doc_pattern, 422)
                assert invalid.json()["error"]["code"] == expected

            oversized = http.post(
                documents,
                headers=headers,
                files={"file": ("sample.txt", b"a" * (10 * 1024**2 + 1))},
            )
            checked(oversized, "post", doc_pattern, 413)
            assert oversized.json()["error"]["code"] == "file_too_large"
            assert oversized.json()["error"]["details"] == {"max_size_mb": 10}
            with monkeypatch.context() as disk:
                threshold = settings.min_free_disk_gb * 1024**3
                disk_usage = Mock(return_value=SimpleNamespace(free=threshold - 1))
                disk.setattr(blobs, "shutil", SimpleNamespace(disk_usage=disk_usage))
                low_disk = http.post(
                    documents, headers=headers, files={"file": ("sample.txt", b"txt")}
                )
                checked(low_disk, "post", doc_pattern, 507)
                assert low_disk.json()["error"]["code"] == "insufficient_storage"
                disk_usage.assert_called_once_with(settings.blob_dir.resolve())
                assert not list((settings.blob_dir / "_tmp").glob("*.part"))

                disk_usage.return_value.free = threshold
                for operation in ("write", "fsync"):
                    failing_os = Mock(
                        wraps=os,
                        O_WRONLY=os.O_WRONLY,
                        O_CREAT=os.O_CREAT,
                        O_EXCL=os.O_EXCL,
                        O_NOFOLLOW=getattr(os, "O_NOFOLLOW", 0),
                    )
                    getattr(failing_os, operation).side_effect = OSError(errno.ENOSPC, "disk full")
                    disk.setattr(blobs, "os", failing_os)
                    full_disk = http.post(
                        documents, headers=headers, files={"file": ("sample.txt", b"txt")}
                    )
                    checked(full_disk, "post", doc_pattern, 507)
                    assert full_disk.json()["error"]["code"] == "insufficient_storage"
                    assert not list((settings.blob_dir / "_tmp").glob("*.part"))
                assert http.get(documents).json()["items"] == []

            monkeypatch.setattr(
                blobs,
                "shutil",
                SimpleNamespace(disk_usage=lambda _path: SimpleNamespace(free=10 * 1024**3)),
            )
            data = "Ставка налога составляет 7%."
            response = http.post(
                workspace + "/documents",
                headers=headers,
                files={"file": ("sample.txt", data.encode())},
            )
            assert response.status_code == 202, response.text
            checked(response, "post", "/v1/workspaces/{workspace_id}/documents", 202)
            document = response.json()["id"]
            doc_url = f"{workspace}/documents/{document}"
            for _ in range(10):
                worker.run_one()
                if http.get(doc_url).json()["status"] == "ready":
                    break
            checked(http.get(workspace + "/documents"), "get", doc_pattern)
            current = checked(http.get(doc_url), "get", doc_pattern + "/{document_id}").json()
            personal_folder = http.post(
                workspace + "/folders", headers=headers, json={"name": "Проверка"}
            )
            assert personal_folder.status_code == 201
            folder_id = personal_folder.json()["id"]
            relocated = checked(
                http.patch(
                    doc_url,
                    headers=headers,
                    json={"version": current["version"], "folder_id": folder_id},
                ),
                "patch",
                doc_pattern + "/{document_id}",
            ).json()
            assert relocated["folder_id"] == folder_id
            filtered = http.get(documents, params={"folder_id": folder_id}).json()
            assert [item["id"] for item in filtered["items"]] == [document]
            restored = http.patch(
                doc_url, headers=headers, json={"version": relocated["version"], "folder_id": None}
            )
            assert restored.status_code == 200 and restored.json()["folder_id"] is None
            downloaded = checked(
                http.get(doc_url + "/original"), "get", doc_pattern + "/{document_id}/original"
            )
            assert downloaded.content.decode() == data
            preview = http.get(doc_url + "/preview")
            assert preview.status_code == 200, preview.text
            assert preview.json()["run_status"] == "active"
            blocks = http.get(doc_url + "/preview/blocks")
            assert blocks.status_code == 200, blocks.text
            assert blocks.json()["run_id"] == preview.json()["run_id"]
            assert blocks.json()["items"][0]["location"]["kind"] == "txt"
            old_run = preview.json()["run_id"]
            queued = checked(
                http.post(doc_url + "/reprocess", headers=headers),
                "post",
                doc_pattern + "/{document_id}/reprocess",
                202,
            ).json()
            assert queued["status"] == "ready" and queued["operation"]["state"] == "queued"
            assert http.get(doc_url + "/preview").json()["run_id"] == old_run
            repeat = http.post(doc_url + "/reprocess", headers=headers)
            assert (
                repeat.status_code == 409
                and repeat.json()["error"]["code"] == "document_processing"
            )
            for _ in range(10):
                worker.run_one()
                if http.get(doc_url).json()["operation"] is None:
                    break
            assert http.get(doc_url + "/preview").json()["run_id"] != old_run
            superseded = http.get(doc_url + "/preview", params={"run_id": old_run})
            assert superseded.status_code == 200 and superseded.json()["run_status"] == "superseded"
            from app.domain.common import AccessContext
            from app.repositories.retention import PgRetentionRepository

            app_engine = create_db_engine(APP_DSN)
            try:
                user_id = UUID(account["user"]["id"])
                ws_id = UUID(account["personal_workspace_id"])
                ctx = AccessContext(user_id, ws_id, "owner", "active")
                with UnitOfWorkFactory(app_engine).begin(user_id) as preview_uow:
                    assert (
                        preview_uow.preview.metadata(ctx, UUID(document), run_id=UUID(old_run))[
                            "block_count"
                        ]
                        > 0
                    )
                    with engine.begin() as conn:
                        conn.execute(
                            text(
                                "UPDATE findocs.processing_runs SET superseded_at = "
                                "now() - interval '31 days' WHERE id = :id"
                            ),
                            {"id": old_run},
                        )
                        PgRetentionRepository(conn).cleanup_batch()
                        assert (
                            conn.execute(
                                text("SELECT id FROM findocs.processing_runs WHERE id = :id"),
                                {"id": old_run},
                            ).first()
                            is not None
                        )
                    assert (
                        preview_uow.conn.execute(
                            text(
                                "SELECT count(*) FROM findocs.document_blocks WHERE run_id = :run"
                            ),
                            {"run": old_run},
                        ).scalar_one()
                        > 0
                    )
            finally:
                app_engine.dispose()
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "UPDATE findocs.processing_runs "
                        "SET superseded_at=now() - interval '31 days' WHERE id=:id"
                    ),
                    {"id": old_run},
                )
                PgRetentionRepository(conn).cleanup_batch()
                assert (
                    conn.execute(
                        text("SELECT id FROM findocs.processing_runs WHERE id=:id"), {"id": old_run}
                    ).first()
                    is None
                )
            expired = http.get(doc_url + "/preview", params={"run_id": old_run})
            assert expired.status_code == 404
            assert expired.json()["error"]["code"] == "preview_run_expired"
            partial = http.get(doc_url + "/original", headers={"Range": "bytes=0-4"})
            assert partial.status_code == 206 and partial.content == data.encode()[:5]
            invalid_range = http.get(doc_url + "/original", headers={"Range": "bytes=999-"})
            checked(invalid_range, "get", doc_pattern + "/{document_id}/original", 416)
            assert invalid_range.json()["error"]["code"] == "range_not_satisfiable"
            assert invalid_range.headers["Content-Range"] == f"bytes */{len(data.encode())}"
            with engine.connect() as conn:
                events = conn.execute(
                    text(
                        "SELECT action, meta FROM findocs.audit_events WHERE target_id=:id "
                        "AND action LIKE 'document.%' ORDER BY id"
                    ),
                    {"id": document},
                ).all()
            assert [event.action for event in events] == [
                "document.uploaded",
                "document.downloaded",
                "document.downloaded",
            ]
            assert all(
                event.meta == {"format": "txt", "size_bytes": len(data.encode())}
                for event in events
            )
            response = http.post(workspace + "/chats", headers=headers, json={"title": "Ставка"})
            assert response.status_code == 201, response.text
            chat = f"{workspace}/chats/{response.json()['id']}"
            assert response.json()["title_source"] == "user"
            assert response.json()["version"] == 1
            chat_pattern = "/v1/workspaces/{workspace_id}/chats"
            checked(response, "post", chat_pattern, 201)
            checked(http.get(workspace + "/chats"), "get", chat_pattern)
            checked(http.get(chat), "get", chat_pattern + "/{chat_id}")
            messages = f"{chat}/messages"
            assert http.get(f"{workspace}/chats/{uuid4()}/messages").status_code == 404
            assert http.get(messages).json()["items"] == []
            question = {
                "client_message_id": str(uuid4()),
                "question": "Какова ставка налога?",
                "scope": {"type": "documents", "document_ids": [document]},
                "use_history": False,
            }
            auto = http.post(workspace + "/chats", headers=headers, json={}).json()
            auto_messages = f"{workspace}/chats/{auto['id']}/messages"
            too_long = http.post(
                messages, headers=headers, json=question | {"question": "я" * 2001}
            )
            assert too_long.status_code == 422
            assert too_long.json()["error"]["code"] == "question_too_long"
            assert too_long.json()["error"]["details"] == {"max_length": 2000}
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = pool.submit(http.post, messages, headers=headers, json=question)
                try:
                    assert t1_entered.wait(5)
                    repeat_future = pool.submit(http.post, messages, headers=headers, json=question)
                    assert repeat_at_lock.wait(5)
                    assert not repeat_future.done()
                    release_t1.set()
                    assert started.wait(5)
                    page = http.get(messages, params={"limit": 1}).json()
                    previous_page = http.get(
                        messages, params={"limit": 1, "cursor": page["next_cursor"]}
                    ).json()
                    saved = previous_page["items"][0]
                    assert page["items"][0]["reply_to_id"] == saved["id"]
                    assert saved["client_message_id"] == question["client_message_id"]
                    pending_chat = http.get(chat).json()
                    assert pending_chat["generating"] and pending_chat["version"] == 2
                    stale = http.patch(
                        chat, headers=headers, json={"version": 1, "title": "Старое"}
                    )
                    assert stale.status_code == 409
                    assert stale.json()["error"]["code"] == "version_conflict"
                    repeat = repeat_future.result(timeout=5)
                    assert repeat.status_code == 409
                    assert repeat.json()["error"]["code"] == "message_in_progress"
                    other_key = http.post(
                        messages,
                        headers=headers,
                        json=question | {"client_message_id": str(uuid4())},
                    )
                    assert other_key.status_code == 409
                    busy = other_key.json()["error"]
                    assert busy["code"] == "chat_busy"
                    assert busy["details"]["retry_after_seconds"] > 0
                    wrong_scope = http.post(
                        messages,
                        headers=headers,
                        json=question
                        | {
                            "client_message_id": str(uuid4()),
                            "scope": {"type": "documents", "document_ids": [str(uuid4())]},
                        },
                    )
                    assert wrong_scope.status_code == 409
                    assert wrong_scope.json()["error"]["code"] == "chat_busy"
                    changed = http.post(
                        messages,
                        headers=headers,
                        json=question | {"use_history": True},
                    )
                    assert changed.status_code == 422
                    assert changed.json()["error"]["code"] == "idempotency_mismatch"
                    throttled = http.post(auto_messages, headers=headers, json=question)
                    assert throttled.status_code == 429
                    assert throttled.json()["error"]["code"] == "too_many_requests"
                    assert int(throttled.headers["Retry-After"]) > 0
                finally:
                    release_t1.set()
                    release.set()
                response = pending.result(timeout=5)
            assert response.status_code == 201, response.text
            assert (
                response.json()["user_message"]["client_message_id"]
                == question["client_message_id"]
            )
            assert response.json()["chat"]["version"] == 3
            assert not response.json()["chat"]["generating"]
            answer = response.json()["assistant_message"]
            message_pattern = chat_pattern + "/{chat_id}/messages"
            checked(response, "post", message_pattern, 201)
            checked(http.get(messages), "get", message_pattern)
            assert answer["status"] == "answered"
            auto_response = http.post(auto_messages, headers=headers, json=question)
            assert auto_response.status_code == 201
            assert auto_response.json()["chat"]["title_source"] == "auto"
            assert auto_response.json()["chat"]["title"] == question["question"]
            (source,) = answer["sources"]
            assert source["quote"] == data[source["start_char"] : source["end_char"]]
            source_url = f"{messages}/{answer['id']}/sources/{source['id']}"
            assert http.get(source_url).status_code == 200
            checked(
                http.get(source_url),
                "get",
                message_pattern + "/{message_id}/sources/{source_id}",
            )
            version = http.get(chat).json()["version"]
            archived = checked(
                http.patch(chat, headers=headers, json={"version": version, "status": "archived"}),
                "patch",
                chat_pattern + "/{chat_id}",
            )
            assert archived.json()["status"] == "archived"
            checked(http.post(messages, headers=headers, json=question), "post", message_pattern)
            new_question = question | {"client_message_id": str(uuid4())}
            archived_error = http.post(messages, headers=headers, json=new_question)
            assert archived_error.status_code == 409
            assert archived_error.json()["error"]["code"] == "chat_archived"
            active_messages = f"{workspace}/chats/{auto['id']}/messages"
            before_failure = http.get(f"{workspace}/chats/{auto['id']}").json()["version"]
            unavailable.set()
            llm_failure = question | {"client_message_id": str(uuid4())}
            try:
                failed = http.post(active_messages, headers=headers, json=llm_failure)
            finally:
                unavailable.clear()
            assert failed.status_code == 503, failed.text
            error = failed.json()["error"]
            row = http.get(active_messages).json()["items"][-1]
            assert error["code"] == row["error"]["code"] == "llm_unavailable"
            assert error["details"]["assistant_message_id"] == row["id"]
            assert row["generation_status"] == "failed"
            failed_chat = http.get(f"{workspace}/chats/{auto['id']}").json()
            assert failed_chat["version"] == before_failure + 2
            saved = http.get(active_messages).json()["items"][-2]
            restored = {
                "client_message_id": saved["client_message_id"],
                "question": saved["content"],
                "scope": saved["scope"],
                "use_history": saved["use_history"],
            }
            assert restored == llm_failure
            assert row["reply_to_id"] == saved["id"]
            retry = http.post(active_messages, headers=headers, json=restored)
            assert retry.status_code == 201 and retry.json()["assistant_message"]["id"] == row["id"]
            assert retry.json()["chat"]["version"] == before_failure + 4

            original_open = LocalBlobStorage.open

            def unavailable_extracted(storage, key):
                if key.kind == "extracted_text":
                    raise NotFound("blob_not_found")
                return original_open(storage, key)

            with monkeypatch.context() as missing_blob:
                missing_blob.setattr(LocalBlobStorage, "open", unavailable_extracted)
                corrupt = http.post(
                    active_messages,
                    headers=headers,
                    json=question | {"client_message_id": str(uuid4())},
                )
                assert corrupt.status_code == 503
                assert corrupt.json()["error"]["code"] == "service_unavailable"

            def expire_pending(url):
                pending = http.get(url).json()["items"][-1]
                assert pending["generation_status"] == "pending"
                with engine.begin() as conn:
                    conn.execute(
                        text("""
                            UPDATE findocs.chat_messages
                            SET updated_at=now() - interval '1 hour' WHERE id=:id
                            """),
                        {"id": UUID(pending["id"])},
                    )
                chat_url = url.removesuffix("/messages")
                version = http.get(chat_url).json()["version"]
                worker.sweep(90)
                assert http.get(chat_url).json()["version"] == version + 1
                worker.sweep(90)
                assert http.get(chat_url).json()["version"] == version + 1
                return pending["id"]

            interrupted_question = question | {"client_message_id": str(uuid4())}
            started.clear()
            release.clear()
            with ThreadPoolExecutor(max_workers=1) as pool:
                generating = pool.submit(
                    http.post, active_messages, headers=headers, json=interrupted_question
                )
                try:
                    assert started.wait(5)
                    interrupted_id = expire_pending(active_messages)
                finally:
                    release.set()
                interrupted = generating.result(timeout=5)
            checked(interrupted, "post", message_pattern, 503)
            error = interrupted.json()["error"]
            assert error["code"] == "service_unavailable"
            assert error["details"]["assistant_message_id"] == interrupted_id
            swept = http.get(active_messages).json()["items"][-1]
            assert swept["generation_status"] == "failed"
            assert swept["error"]["code"] == "generation_interrupted"
            assert not swept["content"] and not swept["sources"]

            retry_question = question | {"client_message_id": str(uuid4())}
            started.clear()
            release.clear()
            with client() as retry_browser, ThreadPoolExecutor(max_workers=1) as pool:
                retry_browser.cookies.update(http.cookies)
                generating = pool.submit(
                    http.post, active_messages, headers=headers, json=retry_question
                )
                try:
                    assert started.wait(5)
                    retried_id = expire_pending(active_messages)
                    winner = retry_browser.post(
                        active_messages, headers=headers, json=retry_question
                    )
                    assert (
                        winner.status_code == 201
                        and winner.json()["assistant_message"]["id"] == retried_id
                    )
                finally:
                    release.set()
                late = generating.result(timeout=5)
            assert late.status_code == 200 and late.json() == winner.json()

            deleted_chat = http.post(f"{workspace}/chats", headers=headers, json={})
            assert deleted_chat.status_code == 201
            deleted_chat_url = f"{workspace}/chats/{deleted_chat.json()['id']}"
            started.clear()
            release.clear()
            with ThreadPoolExecutor(max_workers=1) as pool:
                generating = pool.submit(
                    http.post, deleted_chat_url + "/messages", headers=headers, json=new_question
                )
                try:
                    assert started.wait(5)
                    assert http.delete(deleted_chat_url, headers=headers).status_code == 204
                finally:
                    release.set()
                late = generating.result(timeout=5)
            assert late.status_code == 404 and late.json()["error"]["code"] == "chat_not_found"

            started.clear()
            release.clear()
            with ThreadPoolExecutor(max_workers=1) as pool:
                generating = pool.submit(
                    http.post,
                    active_messages,
                    headers=headers,
                    json=new_question,
                )
                try:
                    assert started.wait(5)
                    checked(
                        http.delete(doc_url, headers=headers),
                        "delete",
                        doc_pattern + "/{document_id}",
                        204,
                    )
                    assert http.get(source_url).status_code == 410
                    with engine.connect() as conn:
                        deleted_audit = conn.execute(
                            text(
                                "SELECT meta FROM findocs.audit_events WHERE target_id=:id "
                                "AND action='document.deleted'"
                            ),
                            {"id": document},
                        ).scalar_one()
                    assert deleted_audit == {"format": "txt", "size_bytes": len(data.encode())}

                    def fail_purge(_lease):
                        raise RuntimeError("test purge failure")

                    with monkeypatch.context() as failed_purge:
                        failed_purge.setattr(worker, "purge", fail_purge)
                        for attempt in range(1, 6):
                            assert worker.run_one()
                            with engine.begin() as conn:
                                retried = conn.execute(
                                    text("""
                                        UPDATE findocs.jobs SET run_after=now()
                                        WHERE document_id=:doc AND kind='purge_document'
                                        RETURNING attempts, last_error_code, status
                                    """),
                                    {"doc": UUID(document)},
                                ).one()
                            assert (retried.attempts, retried.last_error_code) == (
                                attempt,
                                "purge_failed",
                            )
                        assert retried.status == "failed"
                    worker.recover_document_purges()
                    with engine.begin() as conn:
                        assert (
                            conn.execute(
                                text(
                                    "SELECT count(*) FROM findocs.jobs WHERE document_id=:doc "
                                    "AND kind='purge_document' AND status IN ('queued','running')"
                                ),
                                {"doc": UUID(document)},
                            ).scalar_one()
                            == 0
                        )
                        conn.execute(
                            text(
                                "UPDATE findocs.jobs SET finished_at=now()-interval '9 minutes' "
                                "WHERE document_id=:doc AND kind='purge_document' "
                                "AND status='failed'"
                            ),
                            {"doc": UUID(document)},
                        )
                    worker.recover_document_purges()
                    worker.recover_document_purges()
                    with engine.connect() as conn:
                        assert (
                            conn.execute(
                                text(
                                    "SELECT count(*) FROM findocs.jobs WHERE document_id=:doc "
                                    "AND kind='purge_document' AND status='queued'"
                                ),
                                {"doc": UUID(document)},
                            ).scalar_one()
                            == 1
                        )
                    assert worker.run_one()
                    with engine.connect() as conn:
                        assert (
                            conn.execute(
                                text("SELECT count(*) FROM findocs.documents WHERE id=:doc"),
                                {"doc": UUID(document)},
                            ).scalar_one()
                            == 0
                        )
                        assert (
                            conn.execute(
                                text("SELECT count(*) FROM findocs.chunks WHERE document_id=:doc"),
                                {"doc": UUID(document)},
                            ).scalar_one()
                            == 0
                        )
                        assert (
                            conn.execute(
                                text(
                                    "SELECT bool_and(quote='' AND redacted_at IS NOT NULL) "
                                    "FROM findocs.message_sources WHERE document_id=:doc"
                                ),
                                {"doc": UUID(document)},
                            ).scalar_one()
                            is True
                        )
                    worker.sweep(90)
                    ws_id, doc_id = UUID(account["personal_workspace_id"]), UUID(document)
                    blob_keys = (
                        BlobKey(ws_id, doc_id, "original"),
                        BlobKey(ws_id, doc_id, "extracted_text", UUID(source["run_id"])),
                    )
                    for key in blob_keys:
                        with worker.storage.open(key) as stored:
                            assert stored.read()
                    with engine.begin() as conn:
                        remaining = conn.execute(
                            text("""
                                UPDATE findocs.blob_objects
                                SET not_before=now() - interval '1 second'
                                WHERE storage_key = ANY(:keys) AND state='deleting'
                                  AND not_before - updated_at = interval '24 hours'
                                """),
                            {"keys": [key.path() for key in blob_keys]},
                        )
                        assert remaining.rowcount == 2
                    worker.sweep(90)
                    for key in blob_keys:
                        with pytest.raises(NotFound):
                            worker.storage.open(key)
                finally:
                    release.set()
                deleted_context = generating.result(timeout=5)
            assert deleted_context.status_code == 409, deleted_context.text
            error = deleted_context.json()["error"]
            assert error["code"] == "context_changed"
            last = http.get(active_messages).json()["items"][-1]
            assert last["id"] == error["details"]["assistant_message_id"]
            assert last["error"]["code"] == "context_changed"
            assert last["generation_status"] == "failed"
            assert not last["content"] and not last["sources"]
            assert http.get(source_url).status_code == 410
            assert http.post(messages, headers=headers, json=question).json()["assistant_message"][
                "redacted"
            ]
            checked(
                http.delete(f"{workspace}/chats/{auto['id']}", headers=headers),
                "delete",
                chat_pattern + "/{chat_id}",
                204,
            )
            checked(
                http.post("/api/v1/auth/logout", headers=headers), "post", "/v1/auth/logout", 204
            )

        with client() as restarted:
            signed = restarted.post(
                "/api/v1/auth/login", headers=origin, json={"email": email, "password": password}
            )
            assert signed.status_code == 200, signed.text
            checked(signed, "post", "/v1/auth/login")
            assert restarted.get(messages).json()["items"][-1]["redacted"]
            headers = origin | {"x-csrf-token": signed.json()["csrf_token"]}
            new_password = "новый синтетический пароль 61"
            checked(
                restarted.post(
                    "/api/v1/auth/password/change",
                    headers=headers,
                    json={
                        "current_password": password,
                        "new_password": new_password,
                    },
                ),
                "post",
                "/v1/auth/password/change",
                204,
            )
            code = checked(
                restarted.post(
                    "/api/v1/auth/recovery-code", headers=headers, json={"password": new_password}
                ),
                "post",
                "/v1/auth/recovery-code",
            ).json()["recovery_code"]
            admin = PgAuth(UnitOfWorkFactory(engine, engine), settings)
            token = admin.issue_recovery(email, code, operator="review-test-operator")
            with engine.connect() as conn:
                audit = conn.execute(
                    text("""
                    SELECT meta FROM findocs.audit_events
                    WHERE action='auth.reset_issued' AND target_id=:id
                    ORDER BY occurred_at DESC LIMIT 1
                    """),
                    {"id": account["user"]["id"]},
                ).scalar_one()
                issued_by = conn.execute(
                    text("""
                    SELECT issued_by FROM findocs.one_time_tokens WHERE token_hash=:hash
                    """),
                    {"hash": digest(token)},
                ).scalar_one()
            assert audit == {"operator": "review-test-operator"}
            assert issued_by == "review-test-operator"
            reset = {"token": token, "new_password": "другой синтетический пароль 82"}
            changed = restarted.post("/api/v1/auth/password/set", headers=origin, json=reset)
            checked(changed, "post", "/v1/auth/password/set")
            assert restarted.get(messages).status_code == 401
            assert (
                restarted.post("/api/v1/auth/password/set", headers=origin, json=reset).status_code
                == 400
            )
            signed = restarted.post(
                "/api/v1/auth/login",
                headers=origin,
                json={
                    "email": email,
                    "password": reset["new_password"],
                },
            )
            assert signed.status_code == 200, signed.text
            headers = origin | {"x-csrf-token": signed.json()["csrf_token"]}
            (session,) = restarted.get("/api/v1/auth/sessions").json()["items"]
            checked(
                restarted.delete(f"/api/v1/auth/sessions/{session['id']}", headers=headers),
                "delete",
                "/v1/auth/sessions/{session_id}",
                204,
            )
            signed = restarted.post(
                "/api/v1/auth/login",
                headers=origin,
                json={
                    "email": email,
                    "password": reset["new_password"],
                },
            )
            assert signed.status_code == 200, signed.text
            headers = origin | {"x-csrf-token": signed.json()["csrf_token"]}
            checked(
                restarted.post("/api/v1/auth/logout-all", headers=headers),
                "post",
                "/v1/auth/logout-all",
                204,
            )
            spec = yaml.safe_load(
                (Path(__file__).resolve().parents[2] / "docs/mvp2.0/openapi.yaml").read_text()
            )
            operations = {
                (method, path)
                for path, item in spec["paths"].items()
                for method, operation in item.items()
                if isinstance(operation, dict) and operation.get("x-increment") == "alpha"
            }
            assert operations <= seen_operations
    finally:
        event.remove(Engine, "before_cursor_execute", observe_replay_lock)
        engine.dispose()


def auth_test_settings(tmp_path):
    return AlphaSettings(
        env="test",
        database_url=APP_DSN,
        worker_database_url=WORKER_DSN,
        cursor_secret="ephemeral-test-cursor-secret",
        blob_dir=tmp_path / "blobs",
        max_users=500,
    )


@pytest.mark.usefixtures("isolated_worker_queue")
def test_pdf_and_docx_through_postgres_worker(tmp_path, monkeypatch):
    from io import BytesIO

    from docx import Document
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    pdf = PdfWriter()
    page = pdf.add_blank_page(width=200, height=200)
    pdf.add_blank_page(width=200, height=200)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): DictionaryObject(
                        {
                            NameObject("/Type"): NameObject("/Font"),
                            NameObject("/Subtype"): NameObject("/Type1"),
                            NameObject("/BaseFont"): NameObject("/Helvetica"),
                        }
                    )
                }
            )
        }
    )
    content = DecodedStreamObject()
    content.set_data(
        b"BT /F1 20 Tf 10 172 Td (Tax rules) Tj ET "
        b"BT /F1 10 Tf 10 145 Td (Tax rate is seven percent.) Tj ET "
        b"10 75 170 50 re S 10 100 m 180 100 l S 95 75 m 95 125 l S "
        b"BT /F1 10 Tf 15 110 Td (Tax) Tj ET "
        b"BT /F1 10 Tf 100 110 Td (Rate) Tj ET "
        b"BT /F1 10 Tf 15 85 Td (VAT) Tj ET "
        b"BT /F1 10 Tf 100 85 Td (7%) Tj ET"
    )
    page.replace_contents(content)
    pdf_bytes = BytesIO()
    pdf.write(pdf_bytes)
    docx = Document()
    docx.sections[0].header.paragraphs[0].text = "Колонтитул"
    docx.add_heading("Условия", level=1)
    docx.add_heading("Ставки", level=3)
    docx.add_paragraph("Ставка составляет семь процентов.")
    table = docx.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Ставка"
    table.cell(0, 1).text = "7%"
    docx_bytes = BytesIO()
    docx.save(docx_bytes)

    settings = auth_test_settings(tmp_path)
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
    origin = {"origin": "http://localhost:5173"}
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as http:
            registered = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"office-{uuid4()}@example.test",
                    "display_name": "Документы",
                    "password": "синтетический пароль 82",
                },
            )
            assert registered.status_code == 201, registered.text
            account = registered.json()
            workspace = f"/api/v1/workspaces/{account['personal_workspace_id']}"
            headers = origin | {"x-csrf-token": account["csrf_token"]}

            def finish_document(document_id, previous_run=None):
                for _ in range(100):
                    assert worker.run_one()
                    with engine.connect() as conn:
                        row = conn.execute(
                            text(
                                "SELECT status, active_run_id, reprocess_state "
                                "FROM findocs.documents WHERE id=:id"
                            ),
                            {"id": document_id},
                        ).one()
                    if row.status == "ready" and (
                        previous_run is None
                        or (str(row.active_run_id) != previous_run and row.reprocess_state is None)
                    ):
                        return
                pytest.fail("Document processing did not finish")

            for fmt, data in [("pdf", pdf_bytes.getvalue()), ("docx", docx_bytes.getvalue())]:
                uploaded = http.post(
                    workspace + "/documents",
                    headers=headers,
                    files={"file": (f"sample.{fmt}", data)},
                )
                assert uploaded.status_code == 202, uploaded.text
                url = f"{workspace}/documents/{uploaded.json()['id']}"
                if fmt == "pdf":
                    # The initial read sees an unprocessed document; publish the run
                    # before it returns to reproduce the former two-read race.
                    from app.repositories.documents import PgDocumentRepository

                    original_get = PgDocumentRepository.get
                    triggered = []
                    uploaded_id = uploaded.json()["id"]

                    def complete_after_read(
                        repo,
                        ctx,
                        document_id,
                        _get=original_get,
                        _id=uploaded_id,
                        _triggered=triggered,
                    ):
                        document = _get(repo, ctx, document_id)
                        if str(document_id) == _id and not _triggered:
                            _triggered.append(True)
                            assert document.active_run_id is None
                            finish_document(document_id)
                        return document

                    with monkeypatch.context() as race:
                        race.setattr(PgDocumentRepository, "get", complete_after_read)
                        during = http.get(url + "/preview/blocks")
                    assert triggered
                    assert during.status_code == 409, during.text
                    assert during.json()["error"]["code"] == "document_not_ready"
                    ready_blocks = http.get(url + "/preview/blocks")
                    assert ready_blocks.status_code == 200
                    assert ready_blocks.json()["run_id"]
                for _ in range(50):
                    record = http.get(url).json()
                    if record["status"] in ("ready", "error"):
                        break
                    assert worker.run_one()
                assert record["format"] == fmt and record["status"] == "ready", record
                preview = http.get(url + "/preview")
                assert preview.status_code == 200, preview.text
                assert_contract_response(
                    preview, "get", "/v1/workspaces/{workspace_id}/documents/{document_id}/preview"
                )
                blocks = http.get(
                    url + "/preview/blocks", params={"page": 1} if fmt == "pdf" else {}
                )
                assert blocks.status_code == 200, blocks.text
                assert_contract_response(
                    blocks,
                    "get",
                    "/v1/workspaces/{workspace_id}/documents/{document_id}/preview/blocks",
                )
                rows = blocks.json()["items"]
                if fmt == "pdf":
                    assert preview.json()["page_count"] == 2
                    assert preview.json()["outline"][0]["title"] == "Tax rules"
                    assert rows[0]["block_type"] == "heading"
                    assert rows[0]["location"]["page"] == 1
                    assert rows[-1]["text"] == "Tax: VAT | Rate: 7%"
                    assert rows[-1]["location"]["table"] == {"table": 1, "row": 2}
                    assert sum(row["text"].count("VAT") for row in rows) == 1
                    chat = http.post(workspace + "/chats", headers=headers, json={})
                    assert chat.status_code == 201, chat.text
                    answer = http.post(
                        f"{workspace}/chats/{chat.json()['id']}/messages",
                        headers=headers,
                        json={
                            "client_message_id": str(uuid4()),
                            "question": "VAT?",
                            "scope": {"type": "documents", "document_ids": [record["id"]]},
                            "use_history": False,
                        },
                    )
                    assert answer.status_code == 201, answer.text
                    sources = answer.json()["assistant_message"]["sources"]
                    table_source = next(source for source in sources if "VAT" in source["quote"])
                    assert table_source["block_id"] == rows[-1]["block_id"]
                    assert table_source["location"] == rows[-1]["location"]
                    original_run = preview.json()["run_id"]
                    assert preview.json()["modes"] == ["pdf_original", "text"]
                    queued = http.post(url + "/reprocess", headers=headers)
                    assert queued.status_code == 202, queued.text
                    original_get = PgDocumentRepository.get
                    triggered = []

                    def replace_after_read(
                        repo,
                        ctx,
                        document_id,
                        _get=original_get,
                        _id=uploaded_id,
                        _triggered=triggered,
                        _original_run=original_run,
                    ):
                        document = _get(repo, ctx, document_id)
                        if str(document_id) == _id and not _triggered:
                            _triggered.append(True)
                            assert str(document.active_run_id) == _original_run
                            finish_document(document_id, _original_run)
                        return document

                    with monkeypatch.context() as race:
                        race.setattr(PgDocumentRepository, "get", replace_after_read)
                        page_before_switch = http.get(url + "/preview/blocks", params={"limit": 1})
                    assert triggered and page_before_switch.status_code == 200
                    first_page = page_before_switch.json()
                    assert first_page["run_id"] == original_run and first_page["next_cursor"]
                    next_page = http.get(
                        url + "/preview/blocks",
                        params={
                            "run_id": original_run,
                            "limit": 1,
                            "cursor": first_page["next_cursor"],
                        },
                    )
                    assert next_page.status_code == 200
                    assert next_page.json()["run_id"] == original_run
                    assert http.get(url).json()["operation"] is None
                    current_preview = http.get(url + "/preview")
                    assert current_preview.status_code == 200
                    assert current_preview.json()["run_id"] != original_run
                    assert current_preview.json()["modes"] == ["pdf_original", "text"]
                    old_preview = http.get(url + "/preview", params={"run_id": original_run})
                    assert old_preview.status_code == 200, old_preview.text
                    assert old_preview.json()["run_status"] == "superseded"
                    assert old_preview.json()["modes"] == ["pdf_original", "text"]
                    assert old_preview.json()["page_count"] == 2
                    old_blocks = http.get(
                        url + "/preview/blocks", params={"run_id": original_run, "page": 1}
                    )
                    assert old_blocks.status_code == 200
                    assert old_blocks.json()["items"][-1]["block_id"] == rows[-1]["block_id"]
                    original = http.get(url + "/original", headers={"Range": "bytes=0-7"})
                    assert original.status_code == 206 and original.content == data[:8]
                    with engine.begin() as conn:
                        conn.execute(
                            text(
                                "UPDATE findocs.processing_runs SET superseded_at = "
                                "now() - interval '31 days' WHERE id=:id"
                            ),
                            {"id": original_run},
                        )
                    expired = http.get(url + "/preview", params={"run_id": original_run})
                    assert expired.status_code == 404
                    assert expired.json()["error"]["code"] == "preview_run_expired"

                    assert record["warnings"] == [{"code": "pages_without_text", "pages": [2]}]
                else:
                    assert record["warnings"] == [{"code": "unsupported_elements_skipped"}]
                    assert "Колонтитул" not in [row["text"] for row in rows]
                    assert preview.json()["outline"][0]["title"] == "Условия"
                    assert [item["level"] for item in preview.json()["outline"]] == [1, 3]
                    assert rows[-1]["location"]["section"] == ["Условия", "Ставки"]
                    assert rows[-1]["text"] == "Ставка | 7%"
                    assert rows[-1]["location"]["table"] == {"table": 1, "row": 1}
                downloaded = http.get(url + "/original", headers={"Range": "bytes=0-7"})
                assert downloaded.status_code == 206 and downloaded.content == data[:8]
            empty_docx = Document()
            empty_docx.add_table(rows=2, cols=2)
            empty_bytes = BytesIO()
            empty_docx.save(empty_bytes)
            uploaded = http.post(
                workspace + "/documents",
                headers=headers,
                files={"file": ("empty.docx", empty_bytes.getvalue())},
            )
            assert uploaded.status_code == 202
            empty_url = f"{workspace}/documents/{uploaded.json()['id']}"
            for _ in range(50):
                document = http.get(empty_url).json()
                if document["status"] in ("ready", "error"):
                    break
                assert worker.run_one()
            assert (document["status"], document["error_code"]) == ("error", "empty_document")
    finally:
        engine.dispose()


def test_delete_account_removes_membership_in_pending_workspace(tmp_path):
    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    password = "синтетический пароль 82"
    app = create_postgres_app(settings)

    def register(client):
        response = client.post(
            "/api/v1/auth/register",
            headers=origin,
            json={
                "email": f"pending-member-{uuid4()}@example.test",
                "display_name": "Участник",
                "password": password,
            },
        )
        assert response.status_code == 201, response.text
        return origin | {"x-csrf-token": response.json()["csrf_token"]}

    with (
        TestClient(app, base_url="https://testserver", client=isolated_test_peer()) as owner,
        TestClient(app, base_url="https://testserver", client=isolated_test_peer()) as member,
    ):
        owner_headers, member_headers = register(owner), register(member)
        created = owner.post("/api/v1/workspaces", headers=owner_headers, json={"name": "Проект"})
        assert created.status_code == 201, created.text
        workspace = created.json()
        path = f"/api/v1/workspaces/{workspace['id']}"
        invitation = owner.post(
            path + "/invitations", headers=owner_headers, json={"role": "viewer"}
        )
        assert invitation.status_code == 201, invitation.text
        token = invitation.json()["invite_url"].split("#token=", 1)[1]
        joined = member.post(
            "/api/v1/invitations/accept", headers=member_headers, json={"token": token}
        )
        assert joined.status_code == 200 and joined.json()["member_count"] == 2, joined.text
        chat = member.post(path + "/chats", headers=member_headers, json={})
        assert chat.status_code == 201, chat.text

        pending = owner.request(
            "DELETE",
            path,
            headers=owner_headers,
            json={"version": workspace["version"], "confirm_name": workspace["name"]},
        )
        assert pending.status_code == 202, pending.text
        deleted = member.request(
            "DELETE", "/api/v1/users/me", headers=member_headers, json={"password": password}
        )
        assert deleted.status_code == 204, deleted.text
        restored = owner.post(
            path + "/restore", headers=owner_headers, json={"version": pending.json()["version"]}
        )
        assert restored.status_code == 200 and restored.json()["member_count"] == 1, restored.text
        members = owner.get(path + "/members")
        assert members.status_code == 200 and len(members.json()["items"]) == 1, members.text
        engine = create_db_engine(WORKER_DSN)
        try:
            with engine.connect() as conn:
                assert (
                    conn.execute(
                        text("SELECT 1 FROM findocs.chats WHERE id = :id"),
                        {"id": chat.json()["id"]},
                    ).scalar_one_or_none()
                    is None
                )
        finally:
            engine.dispose()


def test_stand_operator_provisions_an_account_for_http_login(tmp_path, monkeypatch, capsys):
    import getpass
    import sys

    from app.auth.provision_cli import create_stand_account_command

    settings = auth_test_settings(tmp_path)
    blocklist = tmp_path / "password_blocklist"
    blocklist.write_text("".join(f"blocked-{index}\n" for index in range(100_000)))
    stand = settings.model_copy(
        update={"env": "stand", "registration_mode": "closed", "password_blocklist": blocklist}
    )
    email = f"stand-user-{uuid4()}@example.test"
    password = "синтетический пароль 82"
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: password)
    engine = create_db_engine(WORKER_DSN)
    try:
        service = PgAuth(UnitOfWorkFactory(engine, engine), stand)
        assert create_stand_account_command(["--email", email, "--name", "Тест"], service) == 0
        assert "Код восстановления:" in capsys.readouterr().out
    finally:
        engine.dispose()

    app = create_postgres_app(settings.model_copy(update={"registration_mode": "closed"}))
    with TestClient(app, base_url="https://testserver", client=isolated_test_peer()) as client:
        origin = {"origin": "http://localhost:5173"}
        credentials = {"email": email, "password": password}
        registration = client.post(
            "/api/v1/auth/register", headers=origin, json=credentials | {"display_name": "Тест"}
        )
        assert registration.status_code == 403
        assert registration.json()["error"]["code"] == "registration_closed"
        login = client.post("/api/v1/auth/login", headers=origin, json=credentials)
        assert login.status_code == 200 and login.json()["personal_workspace_id"], login.text


def test_upload_rate_limit_rejects_before_blob_write(tmp_path, monkeypatch):
    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    with TestClient(
        create_postgres_app(settings),
        base_url="https://testserver",
        client=isolated_test_peer(),
    ) as client:
        registration = client.post(
            "/api/v1/auth/register",
            headers=origin,
            json={
                "email": f"upload-limit-{uuid4()}@example.test",
                "display_name": "Тест",
                "password": "синтетический пароль 82",
            },
        )
        assert registration.status_code == 201, registration.text
        account = registration.json()
        headers = origin | {"x-csrf-token": account["csrf_token"]}
        path = f"/api/v1/workspaces/{account['personal_workspace_id']}/documents"
        for _ in range(30):
            response = client.post(path, headers=headers, files={"file": ("sample.txt", b"test")})
            assert response.status_code == 202, response.text

        def unexpected_writer(*args, **kwargs):
            pytest.fail("rate-limited upload attempted to write a blob")

        monkeypatch.setattr(LocalBlobStorage, "open_writer", unexpected_writer)
        response = client.post(path, headers=headers, files={"file": ("sample.txt", b"test")})
        assert response.status_code == 429
        assert response.json()["error"]["code"] == "too_many_requests"
        assert int(response.headers["Retry-After"]) > 0

        async def send_without_reading():
            calls = 0
            messages = []
            cookies = (
                f"{SESSION_COOKIE}={client.cookies.get(SESSION_COOKIE)}; "
                f"{CSRF_COOKIE}={client.cookies.get(CSRF_COOKIE)}"
            )
            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "https",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "root_path": "",
                "client": ("192.0.2.1", 50000),
                "server": ("testserver", 443),
                "headers": [
                    (b"host", b"testserver"),
                    (b"origin", b"http://localhost:5173"),
                    (b"x-csrf-token", account["csrf_token"].encode()),
                    (b"cookie", cookies.encode()),
                    (b"content-type", b"multipart/form-data; boundary=example"),
                ],
            }

            async def receive():
                nonlocal calls
                calls += 1
                await asyncio.Event().wait()

            async def send(message):
                messages.append(message)

            await asyncio.wait_for(client.app(scope, receive, send), timeout=5)
            assert calls == 0
            start = next(
                message for message in messages if message["type"] == "http.response.start"
            )
            assert start["status"] == 429
            assert dict(start["headers"])[b"retry-after"]

        asyncio.run(send_without_reading())


def test_workspace_routes_declare_contract_actions_and_reject_unregistered_action(tmp_path):
    from fastapi import APIRouter

    from app.api.v1.pg_chats import build_pg_chat_routes
    from app.api.v1.pg_documents import build_pg_document_routes
    from app.api.v1.postgres import WORKSPACE_ACTIONS, workspace_route
    from app.domain.documents import DocumentLimits

    app = create_postgres_app(auth_test_settings(tmp_path))
    actual = app.openapi()
    contract_path = Path(__file__).resolve().parents[2] / "docs/mvp2.0/openapi.yaml"
    expected = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    for path, methods in actual["paths"].items():
        if "{workspace_id}" not in path:
            continue
        contract = expected["paths"][path.removeprefix("/api")]
        for method, operation in methods.items():
            assert operation["x-rbac-action"] == contract[method]["x-rbac-action"]

    routes = (
        build_pg_document_routes(None, None, DocumentLimits(50, 1024), b"secret", None).routes
        + build_pg_chat_routes(None, None, MockLLM(), b"secret").routes
    )
    for route in routes:
        if "{workspace_id}" in route.path:
            action = WORKSPACE_ACTIONS[route.operation_id]
            if "GET" not in route.methods:
                assert any(
                    getattr(dependency.call, "workspace_action", None) == action
                    for dependency in route.dependant.dependencies
                )

    router = APIRouter(route_class=workspace_route(None))
    with pytest.raises(ValueError, match="Missing workspace access action"):

        @router.get("/workspaces/{workspace_id}/new", operation_id="unregistered")
        def new_route():
            return {}


def test_database_probe_cancels_slow_sql_and_leaves_pool_usable():
    engine = create_db_engine(APP_DSN)
    factory = UnitOfWorkFactory(engine)
    try:
        with factory.begin() as uow:
            timeout = uow.conn.execute(text("SHOW statement_timeout")).scalar_one()
        with pytest.raises(OperationalError) as error, database_probe_transaction(factory) as uow:
            uow.conn.execute(text("SELECT pg_sleep(3)"))
        assert error.value.orig.sqlstate == "57014"
        with factory.begin() as uow:
            assert uow.conn.execute(text("SELECT 1")).scalar_one() == 1
            assert uow.conn.execute(text("SHOW statement_timeout")).scalar_one() == timeout
    finally:
        engine.dispose()


def test_probe_io_deadline_discards_busy_connection(monkeypatch):
    from app.repositories import db

    engine = create_db_engine(APP_DSN)
    try:
        # Warm the pool first to exercise checkout, query and invalidation on a live session.
        with engine.connect() as conn:
            previous_pid = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
        monkeypatch.setattr(db, "DATABASE_PROBE_TIMEOUT_SECONDS", 0.3)
        with (
            pytest.raises(OperationalError, match="operation timed out"),
            db.database_probe_budget(),
            engine.connect() as conn,
        ):
            conn.execute(text("SELECT pg_sleep(2)"))
        with engine.connect() as conn:
            assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() != previous_pid
    finally:
        engine.dispose()


def test_readiness_does_not_report_success_when_db_cleanup_fails(tmp_path, monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def failed_cleanup(factory):
        with database_probe_transaction(factory) as uow:
            yield uow
        raise OperationalError(None, None, OSError("test database disconnected at checkout return"))

    monkeypatch.setattr("app.alpha_pg.database_probe_transaction", failed_cleanup)
    with TestClient(create_postgres_app(auth_test_settings(tmp_path))) as client:
        response = client.get("/api/ready")
        assert response.status_code == 503
        assert response.json()["checks"]["db"] == "fail"


def test_readiness_rejects_regular_file_at_storage_root(tmp_path):
    settings = auth_test_settings(tmp_path)
    with TestClient(create_postgres_app(settings)) as client:
        assert client.get("/api/ready").json()["checks"]["storage"] == "ok"
        original = settings.blob_dir.with_name("original-blobs")
        settings.blob_dir.rename(original)
        settings.blob_dir.touch(mode=0o700)

        response = client.get("/api/ready")
        assert response.status_code == 503
        assert response.json()["checks"] == {
            "db": "ok",
            "migrations": "ok",
            "storage": "fail",
            "llm": "ok",
        }

        settings.blob_dir.unlink()
        original.rename(settings.blob_dir)
        assert client.get("/api/ready").status_code == 200


@pytest.mark.usefixtures("isolated_worker_queue")
def test_long_follow_up_uses_previous_question_for_search(tmp_path):
    settings = auth_test_settings(tmp_path)
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
    origin = {"origin": "http://localhost:5173"}
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as client:
            registration = client.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"history-{uuid4()}@example.test",
                    "display_name": "Тест",
                    "password": "синтетический пароль 82",
                },
            )
            assert registration.status_code == 201, registration.text
            account = registration.json()
            headers = origin | {"x-csrf-token": account["csrf_token"]}
            workspace = f"/api/v1/workspaces/{account['personal_workspace_id']}"
            content = "Ставка налога: 7%. Точная величина начисления."
            document = client.post(
                workspace + "/documents",
                headers=headers,
                files={"file": ("sample.txt", content.encode())},
            )
            assert document.status_code == 202, document.text
            document_id = document.json()["id"]
            original = f"{workspace}/documents/{document_id}"
            for _ in range(50):
                worker.run_one()
                if client.get(original).json()["status"] == "ready":
                    break
            assert client.get(original).json()["status"] == "ready"

            chat = client.post(workspace + "/chats", headers=headers, json={})
            assert chat.status_code == 201, chat.text
            messages = f"{workspace}/chats/{chat.json()['id']}/messages"

            def ask(question, *, use_history):
                response = client.post(
                    messages,
                    headers=headers,
                    json={
                        "client_message_id": str(uuid4()),
                        "question": question,
                        "scope": {"type": "documents", "document_ids": [document_id]},
                        "use_history": use_history,
                    },
                )
                assert response.status_code == 201, response.text
                return response.json()["assistant_message"]

            assert ask("Ставка налога?", use_history=False)["status"] == "answered"
            follow_up = "Какая у неё точная величина начисления согласно учебному примеру раздела?"
            assert ask(follow_up, use_history=False)["status"] == "insufficient_info"
            answer = ask(follow_up, use_history=True)
            assert answer["status"] == "answered"
            assert "7%" in answer["sources"][0]["quote"]
    finally:
        engine.dispose()


def test_invalid_text_and_empty_cursors_are_rejected(tmp_path):
    origin = {"origin": "http://localhost:5173"}
    password = "синтетический пароль 82"
    with TestClient(
        create_postgres_app(auth_test_settings(tmp_path)),
        base_url="https://testserver",
        client=isolated_test_peer(),
    ) as client:
        account = client.post(
            "/api/v1/auth/register",
            headers=origin,
            json={
                "email": f"text-{uuid4()}@example.test",
                "display_name": "Тест",
                "password": password,
            },
        )
        assert account.status_code == 201
        headers = origin | {"x-csrf-token": account.json()["csrf_token"]}
        workspace = f"/api/v1/workspaces/{account.json()['personal_workspace_id']}"
        chats = f"{workspace}/chats"
        documents = f"{workspace}/documents"
        invalid = "a\0b"
        failures = (
            client.post(chats, headers=headers, json={"title": invalid}),
            client.post(
                "/api/v1/auth/login",
                headers=origin,
                json={"email": f"{invalid}@example.test", "password": password},
            ),
            *(client.get(path, params={"q": invalid}) for path in (chats, documents)),
        )
        for response in failures:
            assert response.status_code == 422, response.text
            assert response.json()["error"]["code"] == "validation_error"

        chat = client.post(chats, headers=headers, json={})
        assert chat.status_code == 201
        messages = f"{chats}/{chat.json()['id']}/messages"
        response = client.post(
            messages,
            headers=headers,
            json={
                "client_message_id": str(uuid4()),
                "question": invalid,
                "scope": {"type": "workspace"},
                "use_history": False,
            },
        )
        assert response.status_code == 422, response.text
        for path in (chats, documents, messages):
            response = client.get(path, params={"cursor": ""})
            assert response.status_code == 400, response.text
            assert response.json()["error"]["code"] == "invalid_cursor"


def test_document_reads_preserve_supported_warning_shapes(tmp_path):
    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    engine = create_db_engine(WORKER_DSN)
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as client:
            response = client.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"warnings-{uuid4()}@example.test",
                    "display_name": "Тест",
                    "password": "синтетический пароль 82",
                },
            )
            assert response.status_code == 201, response.text
            account = response.json()
            path = f"/api/v1/workspaces/{account['personal_workspace_id']}/documents"
            upload = client.post(
                path,
                headers=origin | {"x-csrf-token": account["csrf_token"]},
                files={"file": ("sample.txt", b"sample")},
            )
            assert upload.status_code == 202, upload.text
            document_id = upload.json()["id"]
            warnings = [
                {"code": "content_truncated"},
                {"code": "unsupported_elements_skipped"},
                {"code": "pages_without_text", "pages": [2]},
            ]
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE findocs.documents SET warnings=CAST(:data AS jsonb) WHERE id=:id"),
                    {"id": document_id, "data": json.dumps(warnings)},
                )
                conn.execute(
                    text("UPDATE findocs.jobs SET status='cancelled' WHERE document_id=:id"),
                    {"id": document_id},
                )
            single = client.get(f"{path}/{document_id}")
            listing = client.get(path)
            assert single.status_code == listing.status_code == 200
            assert single.json()["warnings"] == warnings
            assert listing.json()["items"][0]["warnings"] == warnings
    finally:
        engine.dispose()


@pytest.mark.usefixtures("isolated_worker_queue")
def test_worker_rejects_a_nul_in_txt_without_retry(tmp_path):
    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    engine = create_db_engine(WORKER_DSN)
    try:
        worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as client:
            signed = client.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"nul-{uuid4()}@example.test",
                    "display_name": "Тест",
                    "password": "синтетический пароль 82",
                },
            )
            assert signed.status_code == 201, signed.text
            account = signed.json()
            path = f"/api/v1/workspaces/{account['personal_workspace_id']}/documents"
            upload = client.post(
                path,
                headers=origin | {"x-csrf-token": account["csrf_token"]},
                files={"file": ("sample.txt", b"a" * 8192 + b"\0")},
            )
            assert upload.status_code == 202
            document_id = upload.json()["id"]
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE findocs.jobs SET run_after='1900-01-01' WHERE document_id=:id"),
                    {"id": document_id},
                )
            assert worker.run_one()
            document = client.get(f"{path}/{document_id}").json()
            assert (document["status"], document["error_code"]) == ("error", "document_corrupted")
            with engine.connect() as conn:
                job = conn.execute(
                    text("SELECT status, attempts FROM findocs.jobs WHERE document_id=:id"),
                    {"id": document_id},
                ).one()
            assert tuple(job) == ("failed", 1)
    finally:
        engine.dispose()


def test_parallel_upload_quota_reclaims_unpublished_blob(tmp_path, monkeypatch):
    settings = auth_test_settings(tmp_path).model_copy(
        update={"max_documents": 1, "min_free_disk_gb": 0}
    )
    publishing = Barrier(2)
    ensure_dirs = LocalBlobStorage._ensure_parent_dirs

    def synchronize_publish(storage, target):
        publishing.wait(timeout=5)
        ensure_dirs(storage, target)

    monkeypatch.setattr(LocalBlobStorage, "_ensure_parent_dirs", synchronize_publish)
    engine = create_db_engine(WORKER_DSN)
    origin = {"origin": "http://localhost:5173"}
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as http:
            registered = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"quota-{uuid4()}@example.test",
                    "display_name": "Автор",
                    "password": "случайная строка для пароля 83",
                },
            )
            assert registered.status_code == 201, registered.text
            account = registered.json()
            workspace = UUID(account["personal_workspace_id"])
            documents = f"/api/v1/workspaces/{workspace}/documents"
            headers = origin | {"x-csrf-token": account["csrf_token"]}

            def upload(index):
                return http.post(
                    documents, headers=headers, files={"file": (f"{index}.txt", b"sample")}
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                accepted, rejected = sorted(pool.map(upload, range(2)), key=lambda r: r.status_code)
            assert (accepted.status_code, rejected.status_code) == (202, 409), rejected.text
            assert rejected.json()["error"]["code"] == "document_limit_reached"
            assert rejected.json()["error"]["details"] == {"limit": 1, "used": 1}
            assert len(http.get(documents).json()["items"]) == 1

            with engine.begin() as conn:
                discarded = conn.execute(
                    text("""
                        SELECT storage_key, not_before <= now() AS expired
                        FROM findocs.blob_objects WHERE workspace_id=:ws AND state='pending'
                        """),
                    {"ws": workspace},
                ).one()
            abandoned_path = settings.blob_dir / discarded.storage_key
            assert abandoned_path.is_file() and discarded.expired
            gc = BlobGarbageCollector()
            storage = LocalBlobStorage(settings.blob_dir)
            assert gc.cleanup_batch(UnitOfWorkFactory(engine, engine), storage) >= 1
            assert not abandoned_path.exists()
            accepted_url = f"{documents}/{accepted.json()['id']}"
            assert http.get(accepted_url + "/original").content == b"sample"
            assert http.delete(accepted_url, headers=headers).status_code == 204
    finally:
        engine.dispose()


def test_login_switches_account_and_revokes_incoming_session(tmp_path):
    origin = {"origin": "http://localhost:5173"}
    password = "случайная строка для пароля 83"
    with TestClient(
        create_postgres_app(auth_test_settings(tmp_path)),
        base_url="https://testserver",
        client=isolated_test_peer(),
    ) as http:
        accounts = []
        for _ in range(2):
            email = f"switch-{uuid4()}@example.test"
            created = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={"email": email, "display_name": "Автор", "password": password},
            )
            assert created.status_code == 201, created.text
            accounts.append(email)
        old_token = http.cookies.get(SESSION_COOKIE)
        signed = http.post(
            "/api/v1/auth/login", headers=origin, json={"email": accounts[0], "password": password}
        )
        assert signed.status_code == 200, signed.text
        assert http.get("/api/v1/auth/me").status_code == 200
        http.cookies.clear()
        http.cookies.set(SESSION_COOKIE, old_token)
        expired = http.get("/api/v1/auth/me")
        assert expired.status_code == 401
        assert expired.json()["error"]["code"] == "session_expired"


def test_registration_and_login_throttle_boundaries(tmp_path):
    origin = {"origin": "http://localhost:5173"}
    suffix = uuid4()
    password = "случайная строка для пароля 83"
    with TestClient(
        create_postgres_app(auth_test_settings(tmp_path)),
        base_url="https://testserver",
        client=isolated_test_peer(),
    ) as http:
        for i in range(6):
            response = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"limit-{i}-{suffix}@example.test",
                    "display_name": "Автор",
                    "password": password,
                },
            )
            assert response.status_code == (201 if i < 5 else 429), response.text
        login = {"email": f"limit-0-{suffix}@example.test", "password": password}
        for _ in range(6):
            response = http.post("/api/v1/auth/login", headers=origin, json=login)
            assert response.status_code == 200, response.text
        for _ in range(5):
            wrong = http.post(
                "/api/v1/auth/login", headers=origin, json=login | {"password": "ошибка"}
            )
            assert wrong.status_code == 401, wrong.text
        blocked = http.post("/api/v1/auth/login", headers=origin, json=login)
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "too_many_requests"
        assert int(blocked.headers["Retry-After"]) > 0


def test_recovery_issue_checks_the_code_after_waiting_for_user_lock(tmp_path, monkeypatch):
    from app.api.alpha_http import ApiError

    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    engine = create_db_engine(WORKER_DSN)
    admin = PgAuth(UnitOfWorkFactory(engine, engine), settings)
    email = f"recovery-{uuid4()}@example.test"
    password = "отдельная строка для пароля 271"
    waiting, release = Event(), Event()
    lock = PgAuth.lock_user

    def pause_worker_lock(uow, user_id):
        if uow.conn.engine.url.username == "findocs_worker" and not release.is_set():
            waiting.set()
            assert release.wait(5)
        return lock(uow, user_id)

    monkeypatch.setattr(PgAuth, "lock_user", staticmethod(pause_worker_lock))
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as http:
            registered = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": email,
                    "display_name": "Автор",
                    "password": password,
                },
            )
            assert registered.status_code == 201, registered.text
            account = registered.json()
            with ThreadPoolExecutor(max_workers=1) as pool:
                issue = pool.submit(admin.issue_recovery, email, account["recovery_code"])
                try:
                    assert waiting.wait(5)
                    changed = http.post(
                        "/api/v1/auth/recovery-code",
                        headers=origin | {"x-csrf-token": account["csrf_token"]},
                        json={"password": password},
                    )
                    assert changed.status_code == 200, changed.text
                finally:
                    release.set()
                with pytest.raises(ApiError, match="Неверный код"):
                    issue.result(timeout=5)
            assert admin.issue_recovery(email, changed.json()["recovery_code"])
    finally:
        engine.dispose()


def test_recovery_regeneration_rechecks_password_after_concurrent_reset(tmp_path, monkeypatch):
    from sqlalchemy import text

    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    engine = create_db_engine(WORKER_DSN)
    admin = PgAuth(UnitOfWorkFactory(engine, engine), settings)
    email = f"regen-{uuid4()}@example.test"
    password = "отдельная строка для пароля 271"
    waiting, release = Event(), Event()
    lock = PgAuth.lock_user

    def pause_regeneration_lock(uow, user_id):
        scoped = uow.conn.execute(text("SELECT findocs.app_current_user_id()")).scalar_one()
        if scoped is not None and not release.is_set():
            waiting.set()
            assert release.wait(5)
        return lock(uow, user_id)

    monkeypatch.setattr(PgAuth, "lock_user", staticmethod(pause_regeneration_lock))
    try:
        with (
            TestClient(
                create_postgres_app(settings),
                base_url="https://testserver",
                client=isolated_test_peer(),
            ) as http,
            TestClient(
                create_postgres_app(settings),
                base_url="https://testserver",
                client=isolated_test_peer(),
            ) as guest,
        ):
            registered = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": email,
                    "display_name": "Автор",
                    "password": password,
                },
            )
            assert registered.status_code == 201, registered.text
            account = registered.json()
            token = admin.issue_recovery(email, account["recovery_code"])
            with ThreadPoolExecutor(max_workers=1) as pool:
                regenerate = pool.submit(
                    http.post,
                    "/api/v1/auth/recovery-code",
                    headers=origin | {"x-csrf-token": account["csrf_token"]},
                    json={"password": password},
                )
                try:
                    assert waiting.wait(5)
                    reset = guest.post(
                        "/api/v1/auth/password/set",
                        headers=origin,
                        json={
                            "token": token,
                            "new_password": "совсем другая строка 483",
                        },
                    )
                    assert reset.status_code == 200, reset.text
                finally:
                    release.set()
                pending = regenerate.result(timeout=5)
                assert pending.status_code == 401, pending.text
                assert pending.json()["error"]["code"] == "invalid_credentials"
            assert admin.issue_recovery(email, reset.json()["recovery_code"])
    finally:
        engine.dispose()


def test_postgres_session_errors_distinguish_unknown_idle_absolute_and_revoked(tmp_path):
    settings = auth_test_settings(tmp_path)
    origin = {"origin": "http://localhost:5173"}
    email = f"session-{uuid4()}@example.test"
    password = "отдельная строка для пароля 271"
    engine = create_db_engine(WORKER_DSN)
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as http:
            response = http.get("/api/v1/auth/me")
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "unauthenticated"
            response = http.get(
                "/api/v1/auth/me",
                headers={"cookie": f"{SESSION_COOKIE}=unknown"},
            )
            assert response.json()["error"]["code"] == "unauthenticated"
            registered = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": email,
                    "display_name": "Автор",
                    "password": password,
                },
            )
            assert registered.status_code == 201
            for update in (
                "idle_expires_at = now() - interval '1 minute'",
                "expires_at = now() - interval '1 minute'",
                "revoked_at = now(), revoke_reason = 'logout'",
            ):
                signed = http.post(
                    "/api/v1/auth/login",
                    headers=origin,
                    json={
                        "email": email,
                        "password": password,
                    },
                )
                assert signed.status_code == 200
                token_hash = digest(http.cookies[SESSION_COOKIE])
                with engine.begin() as conn:
                    conn.execute(
                        text(f"UPDATE findocs.auth_sessions SET {update} WHERE token_hash=:hash"),
                        {"hash": token_hash},
                    )
                denied = http.get("/api/v1/auth/me")
                assert denied.status_code == 401
                assert denied.json()["error"]["code"] == "session_expired"
    finally:
        engine.dispose()


@pytest.mark.usefixtures("isolated_worker_queue")
def test_postgres_question_with_filler_terms_finds_source(tmp_path):
    settings = AlphaSettings(
        env="test",
        database_url=APP_DSN,
        worker_database_url=WORKER_DSN,
        cursor_secret="ephemeral-test-cursor-secret",
        blob_dir=tmp_path / "blobs",
        max_users=500,
    )
    engine = create_db_engine(WORKER_DSN)
    worker = Worker(UnitOfWorkFactory(engine, engine), LocalBlobStorage(settings.blob_dir))
    origin = {"origin": "http://localhost:5173"}
    try:
        with TestClient(
            create_postgres_app(settings),
            base_url="https://testserver",
            client=isolated_test_peer(),
        ) as http:
            registered = http.post(
                "/api/v1/auth/register",
                headers=origin,
                json={
                    "email": f"university-{uuid4()}@example.test",
                    "display_name": "Тест",
                    "password": "синтетический пароль 82",
                },
            )
            assert registered.status_code == 201, registered.text
            account = registered.json()
            headers = origin | {"x-csrf-token": account["csrf_token"]}
            workspace = f"/api/v1/workspaces/{account['personal_workspace_id']}"
            source_text = "Университет основан в 1990."
            uploaded = http.post(
                workspace + "/documents",
                headers=headers,
                files={"file": ("sample.txt", source_text.encode())},
            )
            assert uploaded.status_code == 202, uploaded.text
            document = uploaded.json()["id"]
            for _ in range(10):
                worker.run_one()
                if http.get(f"{workspace}/documents/{document}").json()["status"] == "ready":
                    break
            assert http.get(f"{workspace}/documents/{document}").json()["status"] == "ready"
            created = http.post(workspace + "/chats", headers=headers, json={})
            assert created.status_code == 201, created.text
            response = http.post(
                f"{workspace}/chats/{created.json()['id']}/messages",
                headers=headers,
                json={
                    "client_message_id": str(uuid4()),
                    "question": "В каком году основан университет?",
                    "scope": {"type": "documents", "document_ids": [document]},
                    "use_history": False,
                },
            )
            assert response.status_code == 201, response.text
            answer = response.json()["assistant_message"]
            assert answer["status"] == "answered"
            (source,) = answer["sources"]
            assert source["quote"] == source_text[source["start_char"] : source["end_char"]]
    finally:
        engine.dispose()


def test_unexpected_storage_error_logs_only_safe_sqlstate(tmp_path, caplog):
    import logging

    from starlette.requests import Request

    from app.domain.exceptions import IntegrityViolation, StorageLayerError

    app = create_postgres_app(auth_test_settings(tmp_path))
    request = Request({"type": "http", "headers": [], "state": {"request_id": "test-request"}})
    cause = RuntimeError("private SQL and document content")
    cause.orig = SimpleNamespace(sqlstate="23505")
    error = IntegrityViolation("private_constraint", "secret database detail")
    error.__cause__ = cause
    with caplog.at_level(logging.ERROR, logger="uvicorn.error.findocs"):
        response = asyncio.run(app.exception_handlers[StorageLayerError](request, error))
    assert response.status_code == 500
    assert "test-request" in caplog.text and "IntegrityViolation" in caplog.text
    assert "sqlstate=23505" in caplog.text
    assert "private" not in caplog.text and "secret" not in caplog.text
    assert b"private" not in response.body and b"secret" not in response.body


def test_readiness_detects_blob_sync_failure(tmp_path, monkeypatch, caplog):
    import errno

    settings = auth_test_settings(tmp_path)
    with TestClient(create_postgres_app(settings)) as client:
        assert client.get("/api/ready").json()["checks"]["storage"] == "ok"

        def fail(_directory):
            raise PermissionError(errno.EACCES, "private content", str(tmp_path))

        monkeypatch.setattr(LocalBlobStorage, "_fsync_dir", staticmethod(fail))
        response = client.get("/api/ready")
        assert response.status_code == 503
        assert response.json()["checks"]["storage"] == "fail"
        assert "PermissionError" in caplog.text
        assert str(tmp_path) not in caplog.text
        assert "private content" not in caplog.text


def test_storage_unavailable_log_includes_safe_request_id(tmp_path, caplog):
    import errno
    import logging

    from starlette.requests import Request

    from app.domain.exceptions import StorageLayerError, StorageUnavailable

    app = create_postgres_app(auth_test_settings(tmp_path))
    request = Request({"type": "http", "headers": [], "state": {"request_id": "upload-request"}})
    error = StorageUnavailable("blob_write_failed", "private content")
    error.__cause__ = PermissionError(errno.EACCES, "secret content", str(tmp_path))
    with caplog.at_level(logging.ERROR, logger="uvicorn.error.findocs"):
        response = asyncio.run(app.exception_handlers[StorageLayerError](request, error))
    assert response.status_code == 503
    assert "upload-request" in caplog.text and "blob_write_failed" in caplog.text
    assert "PermissionError" in caplog.text and "errno=13" in caplog.text
    assert str(tmp_path) not in caplog.text and "secret content" not in caplog.text
    assert b"private" not in response.body and b"secret" not in response.body

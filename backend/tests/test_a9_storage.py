import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import test_a5_chats_scope as storage
from sqlalchemy import text

from app.admin.recovery import verify
from app.api.v1.postgres import document_view
from app.domain.common import AccessContext
from app.domain.exceptions import IntegrityViolation
from app.repositories.blobs import LocalBlobStorage

uow_factory = storage.uow_factory


@pytest.fixture
def published(uow_factory, tmp_path):
    uid, ws, doc = uuid4(), uuid4(), uuid4()
    with uow_factory.begin() as u:
        assert not hasattr(u, "recovery")
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws,
            email=f"{uid}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="Recovery",
            now=datetime.now(UTC),
        )
        u.commit()
    body = "Проверка"
    run = storage._publish_txt(
        uow_factory,
        LocalBlobStorage(tmp_path),
        AccessContext(uid, ws, "owner", "active"),
        doc,
        "sample.txt",
        body,
    )
    return AccessContext(uid, ws, "owner", "active"), doc, run, body


def test_storage_refs_match_blob_inventory(uow_factory, published):
    _, doc, run, body = published
    with uow_factory.begin_service() as u:
        refs = [r for r in u.recovery.storage_refs() if r.document_id == doc]
        assert [(r.kind, r.run_id) for r in refs] == [("original", None), ("extracted_text", run)]
        assert all(r.sha256 == hashlib.sha256(body.encode()).hexdigest() for r in refs)
        assert all(r.size_bytes == len(body.encode()) for r in refs)
        u.conn.execute(
            text("UPDATE findocs.blob_objects SET sha256=:bad WHERE storage_key=:k"),
            {"bad": bytes(32), "k": refs[1].key},
        )
        with pytest.raises(IntegrityViolation):
            list(u.recovery.storage_refs())


@pytest.mark.parametrize("running", [False, True])
def test_original_missing_repair(uow_factory, published, tmp_path, monkeypatch, running):
    ctx, doc, run, _ = published
    with uow_factory.begin_service() as u:
        repo = type(u.recovery)
        inventory = repo.storage_refs
        # The temporary volume contains only this document, even on a shared test DB.
        monkeypatch.setattr(
            repo, "storage_refs", lambda self: (r for r in inventory(self) if r.document_id == doc)
        )
        original, extracted = u.recovery.storage_refs()
        with pytest.raises(ValueError):
            u.recovery.mark_original_missing(extracted)
    (tmp_path / original.key).unlink()
    assert verify(uow_factory, tmp_path)["errors"] == ["original_missing"]
    with uow_factory.begin(ctx.user_id) as u:
        assert u.documents.get(ctx, doc).version == original.document_version
        pending = u.documents.request_reprocess(u, ctx, doc)
        u.commit()
    with uow_factory.begin_service() as u:
        assert not u.recovery.mark_original_missing(original)
        if running:
            u.conn.execute(
                text("""
                UPDATE findocs.jobs SET status='running', lease_token=:token,
                    lease_until=now()+interval '1 minute'
                WHERE document_id=:doc AND status='queued'
            """),
                {"token": uuid4(), "doc": doc},
            )
        u.commit()
    mark = repo.mark_original_missing

    def restore_before_commit(self, ref):
        changed = mark(self, ref)
        (tmp_path / ref.key).write_bytes("Проверка".encode())
        return changed

    with monkeypatch.context() as race:
        race.setattr(repo, "mark_original_missing", restore_before_commit)
        assert verify(uow_factory, tmp_path, repair=True)["errors"] == ["original_missing"]
    with uow_factory.begin(ctx.user_id) as u:
        assert u.documents.get(ctx, doc).active_run_id == run
    (tmp_path / original.key).unlink()
    for _ in range(2):
        assert verify(uow_factory, tmp_path, repair=True)["errors"] == ["original_missing"]
    with uow_factory.begin(ctx.user_id) as u:
        record = u.documents.get(ctx, doc)
        assert (record.status, record.error_code) == ("error", "original_missing")
        assert record.active_run_id is None and record.reprocess_state is None
        assert record.version == pending.version + 1
        assert document_view(record, ctx)["error_code"] == "processing_failed"
    with uow_factory.begin_service() as u:
        assert (
            u.conn.scalar(
                text("SELECT status FROM findocs.processing_runs WHERE id=:run"), {"run": run}
            )
            == "superseded"
        )
        assert (
            u.conn.scalar(
                text("""
            SELECT count(*) FROM findocs.jobs WHERE document_id=:doc
            AND status='cancelled' AND lease_token IS NULL AND lease_until IS NULL
        """),
                {"doc": doc},
            )
            == 1
        )
    assert (tmp_path / extracted.key).is_file()

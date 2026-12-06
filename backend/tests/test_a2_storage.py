from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.blobs import BlobInfo, BlobKey
from app.domain.common import AccessContext
from app.domain.documents import DocumentLimits, DocumentQuery, NewDocument, ProcessingRunResult
from app.domain.exceptions import (
    BlobTooLarge,
    LeaseLost,
    NotFound,
    QuotaExceeded,
    StorageUnavailable,
    VersionConflict,
)
from app.domain.jobs import JobLease
from app.domain.processing import Anchor, ExtractedBlock, ExtractedChunk, ProcessingResult
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory


def _sha256(val: str) -> bytes:
    return hashlib.sha256(val.encode("utf-8")).digest()


def _make_result(doc_id, raw_text: str) -> ProcessingResult:
    return ProcessingResult(
        document_id=doc_id,
        format="txt",
        extracted_text=raw_text,
        blocks=(
            ExtractedBlock(
                position=0,
                block_type="text",
                content=raw_text,
                start_char=0,
                end_char=len(raw_text),
                anchor=Anchor(kind="txt"),
            ),
        ),
        chunks=(
            ExtractedChunk(
                position=0,
                block_position=0,
                content=raw_text,
                start_char=0,
                end_char=len(raw_text),
                token_count=6,
            ),
        ),
        page_count=None,
        warnings=(),
        parser_name="txt-utf8",
        parser_version="1.0",
        pipeline_version=2,
        tokenizer_sha256="0" * 64,
        chunk_size=350,
        chunk_overlap=50,
    )


def test_blob_key_and_local_storage(tmp_path: Path) -> None:
    ws_id = uuid4()
    doc_id = uuid4()
    run_id = uuid4()

    orig = BlobKey(ws_id, doc_id, "original")
    assert orig.path() == f"ws/{ws_id}/doc/{doc_id}/original"
    ext = BlobKey(ws_id, doc_id, "extracted_text", run_id=run_id)
    assert ext.path() == f"ws/{ws_id}/doc/{doc_id}/runs/{run_id}/extracted.txt"

    with pytest.raises(ValueError):
        BlobKey(ws_id, doc_id, "original", run_id=run_id)
    with pytest.raises(ValueError):
        BlobKey(ws_id, doc_id, "extracted_text", run_id=None)

    storage = LocalBlobStorage(tmp_path)
    with storage.open_writer(orig, max_bytes=100) as writer:
        writer.write(b"hello ")
        writer.write(b"world")
        info = writer.finish()

    assert info.size_bytes == 11
    with storage.open(orig) as f:
        assert f.read() == b"hello world"
    with storage.open_range(orig, 6, 11) as f:
        assert f.read() == b"world"

    # Диапазон ограничивает каждое чтение и освобождает дескриптор при выходе.
    with storage.open_range(orig, 1, 5) as ranged:
        assert ranged.read(2) == b"el"
        assert ranged.read(100) == b"lo"
        assert ranged.read() == b""
    assert ranged.closed
    with pytest.raises(ValueError):
        ranged.read()
    with storage.open_range(orig, 0, 0) as empty:
        assert empty.read() == b""
    with storage.open_range(orig, 9, 100) as tail:
        assert tail.read() == b"ld"
    for start, end in [(-1, 1), (2, 1)]:
        with pytest.raises(ValueError):
            storage.open_range(orig, start, end)

    oversized = BlobKey(ws_id, uuid4(), "original")
    with pytest.raises(BlobTooLarge), storage.open_writer(oversized, max_bytes=5) as w:
        w.write(b"123456")

    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    sym_doc = uuid4()
    sym_parent = tmp_path / "ws" / str(ws_id) / "doc"
    sym_parent.mkdir(parents=True, exist_ok=True)
    (sym_parent / str(sym_doc)).symlink_to(tmp_path.parent)
    with pytest.raises(StorageUnavailable):
        storage.open(BlobKey(ws_id, sym_doc, "original"))

    storage.delete(orig)
    storage.delete(orig)
    with pytest.raises(NotFound):
        storage.open(orig)


@pytest.fixture(scope="module")
def uow_factory() -> Iterator[UnitOfWorkFactory]:
    require_db = os.environ.get("FINDOCS_REQUIRE_DB_TESTS") == "1"
    app_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    worker_url = os.environ.get("FINDOCS_TEST_WORKER_DATABASE_URL")
    if not app_url or not worker_url:
        if require_db:
            pytest.fail(
                "FINDOCS_TEST_APP_DATABASE_URL and FINDOCS_TEST_WORKER_DATABASE_URL required"
            )
        pytest.skip("FINDOCS_TEST_APP_DATABASE_URL and FINDOCS_TEST_WORKER_DATABASE_URL required")
    app_engine = create_db_engine(app_url)
    worker_engine = create_db_engine(worker_url)
    try:
        with app_engine.connect() as c1, worker_engine.connect() as c2:
            c1.execute(text("SELECT 1"))
            c2.execute(text("SELECT 1"))
    except Exception as exc:
        app_engine.dispose()
        worker_engine.dispose()
        if require_db or app_url:
            pytest.fail(f"PostgreSQL unavailable: {exc}")
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    yield UnitOfWorkFactory(app_engine, worker_engine)
    app_engine.dispose()
    worker_engine.dispose()


def test_documents_quotas_versioning_and_processing(
    uow_factory: UnitOfWorkFactory, tmp_path: Path
) -> None:
    uid = uuid4()
    ws_id = uuid4()
    now = datetime.now(UTC)

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws_id,
            email=f"a2-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Артём",
            now=now,
        )
        uow.commit()

    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")
    storage = LocalBlobStorage(tmp_path)
    doc_id = uuid4()
    orig_key = BlobKey(ws_id, doc_id, "original")

    with uow_factory.begin(uid) as uow:
        uow.blobs.reserve(uow, orig_key, ws_id, timedelta(hours=1))
        uow.commit()

    raw_text = "Договор аренды: оплата до 5 числа."
    with storage.open_writer(orig_key, max_bytes=1024) as w:
        w.write(raw_text.encode("utf-8"))
        orig_info = w.finish()

    limits = DocumentLimits(max_documents=1, max_storage_bytes=4096)
    with uow_factory.begin(uid) as uow:
        created = uow.documents.create(
            ctx,
            NewDocument(
                id=doc_id,
                workspace_id=ws_id,
                folder_id=None,
                uploaded_by=uid,
                filename="dogovor.txt",
                format="txt",
                blob=orig_info,
            ),
            limits,
        )
        uow.commit()

    assert created.status == "uploaded"
    assert created.version == 1

    with uow_factory.begin(uid) as uow:
        updated = uow.documents.update(ctx, doc_id, version=1, filename="dogovor_v2.txt")
        uow.commit()
    assert updated.version == 2
    with pytest.raises(VersionConflict), uow_factory.begin(uid) as uow:
        uow.documents.update(ctx, doc_id, version=1, filename="stale.txt")

    with uow_factory.begin(uid) as uow:
        page = uow.documents.list(ctx, DocumentQuery(q="v2"))
        assert page.total == 1 and page.items[0].id == doc_id

    run_id = uuid4()
    lease_token = uuid4()
    with uow_factory.begin_service() as uow:
        job_id = uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status = 'running', lease_token = :tok, "
                "lease_until = :lu, attempts = 1 WHERE document_id = :doc_id RETURNING id"
            ),
            {"tok": lease_token, "lu": now + timedelta(minutes=5), "doc_id": doc_id},
        ).scalar_one()
        uow.commit()

    ext_key = BlobKey(ws_id, doc_id, "extracted_text", run_id=run_id)
    with storage.open_writer(ext_key, max_bytes=4096) as w:
        w.write(raw_text.encode("utf-8"))
        ext_info = w.finish()

    good_lease = JobLease(
        job_id=job_id,
        kind="process_document",
        lease_token=lease_token,
        attempt=1,
        max_attempts=3,
        lease_until=now + timedelta(minutes=5),
        workspace_id=ws_id,
        document_id=doc_id,
        payload={"mode": "initial"},
    )
    run_payload = ProcessingRunResult(
        run_id=run_id,
        result=_make_result(doc_id, raw_text),
        extracted_text_blob=ext_info,
        embeddings={},
        stats={"blocks": 1, "chunks": 1},
    )

    # Откат неудачной публикации: blob extracted_text ещё не зарезервирован в blob_objects
    with pytest.raises(NotFound), uow_factory.begin_service() as uow:
        uow.processing.publish_run(uow, good_lease, run_payload)
    with uow_factory.begin(uid) as uow:
        assert uow.documents.get(ctx, doc_id).status == "uploaded"

    # Теперь резервируем blob и проверяем LeaseLost + успешную публикацию
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, ext_key, ws_id, timedelta(hours=1))
        uow.commit()

    bad_lease = JobLease(
        job_id=job_id,
        kind="process_document",
        lease_token=uuid4(),
        attempt=1,
        max_attempts=3,
        lease_until=now + timedelta(minutes=5),
        workspace_id=ws_id,
        document_id=doc_id,
        payload={"mode": "initial"},
    )
    with pytest.raises(LeaseLost), uow_factory.begin_service() as uow:
        uow.processing.publish_run(uow, bad_lease, run_payload)

    with uow_factory.begin_service() as uow:
        outcome = uow.processing.publish_run(uow, good_lease, run_payload)
        uow.commit()
    assert outcome.value == "published"
    with uow_factory.begin(uid) as uow:
        assert uow.documents.get(ctx, doc_id).version == 3
        preview = uow.preview.metadata(ctx, doc_id)
        assert preview["run_id"] == run_id and preview["block_count"] == 1
        blocks, cursor = uow.preview.blocks(ctx, doc_id)
        assert len(blocks) == 1 and blocks[0]["text"] == raw_text and cursor is None

    # Повторная обработка сохраняет готовую версию документа, но меняет её состояние.
    for failure in ("worker", "reaper"):
        token, jid = uuid4(), uuid4()
        with uow_factory.begin_service() as uow:
            uow.conn.execute(
                text(
                    "UPDATE findocs.documents SET reprocess_state='queued', "
                    "reprocess_error_code=NULL WHERE id=:doc"
                ),
                {"doc": doc_id},
            )
            before = uow.conn.execute(
                text("SELECT version FROM findocs.documents WHERE id=:doc"), {"doc": doc_id}
            ).scalar_one()
            until = datetime.now(UTC) + timedelta(minutes=5)
            uow.conn.execute(
                text(
                    "INSERT INTO findocs.jobs (id, kind, dedup_key, workspace_id, document_id, "
                    "status, attempts, max_attempts, lease_token, lease_until) "
                    "VALUES (:jid, 'process_document', :key, :ws, :doc, 'running', 3, 3, "
                    ":token, :until)"
                ),
                {
                    "jid": jid,
                    "key": f"failure:{jid}",
                    "ws": ws_id,
                    "doc": doc_id,
                    "token": token,
                    "until": until,
                },
            )
            if failure == "worker":
                lease = JobLease(jid, "process_document", token, 3, 3, until, ws_id, doc_id, {})
                uow.processing.mark_failed(uow, lease, "processing_failed", retryable=False)
            else:
                uow.conn.execute(
                    text("UPDATE findocs.jobs SET lease_until=:past WHERE id=:jid"),
                    {"past": datetime.now(UTC) - timedelta(seconds=1), "jid": jid},
                )
                # Use this transaction rather than a separate worker connection.
                from app.repositories.jobs import PgJobRepository

                PgJobRepository(uow.conn).reap_expired()
            row = uow.conn.execute(
                text(
                    "SELECT status, reprocess_state, version FROM findocs.documents WHERE id=:doc"
                ),
                {"doc": doc_id},
            ).one()
            assert (row.status, row.reprocess_state, row.version) == ("ready", "failed", before + 1)
            uow.commit()

    # Имитируем running-задачу при soft_delete -> cancel_requested = true
    with uow_factory.begin_service() as uow:
        running_jid = uuid4()
        uow.conn.execute(
            text(
                "INSERT INTO findocs.jobs (id, kind, dedup_key, workspace_id, document_id, "
                "status, lease_token, lease_until) VALUES (:jid, 'process_document', :dk, :ws, "
                ":doc_id, 'running', :tok, :lu)"
            ),
            {
                "jid": running_jid,
                "dk": f"reprocess:{doc_id}",
                "ws": ws_id,
                "doc_id": doc_id,
                "tok": uuid4(),
                "lu": now + timedelta(minutes=5),
            },
        )
        uow.commit()

    with uow_factory.begin(uid) as uow:
        ready_doc = uow.documents.get(ctx, doc_id)
        assert ready_doc.status == "ready"
        assert ready_doc.active_run_id == run_id
        uow.documents.soft_delete(ctx, doc_id)
        uow.commit()

    with uow_factory.begin_service() as uow:
        cancel_req = uow.conn.execute(
            text("SELECT cancel_requested FROM findocs.jobs WHERE id = :jid"),
            {"jid": running_jid},
        ).scalar_one()
        assert cancel_req is True

    with pytest.raises(NotFound), uow_factory.begin(uid) as uow:
        uow.documents.get(ctx, doc_id)


def test_concurrent_quota_and_document_gone(uow_factory: UnitOfWorkFactory, tmp_path: Path) -> None:
    uid = uuid4()
    ws_id = uuid4()
    now = datetime.now(UTC)

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws_id,
            email=f"a2c-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Конкуренция",
            now=now,
        )
        uow.commit()

    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")
    storage = LocalBlobStorage(tmp_path)
    limits = DocumentLimits(max_documents=1, max_storage_bytes=4096)

    d1, d2 = uuid4(), uuid4()
    infos: list[BlobInfo] = []
    for did in (d1, d2):
        key = BlobKey(ws_id, did, "original")
        with uow_factory.begin(uid) as uow:
            uow.blobs.reserve(uow, key, ws_id, timedelta(hours=1))
            uow.commit()
        with storage.open_writer(key, max_bytes=1024) as w:
            w.write(b"concurrent doc")
            infos.append(w.finish())

    barrier = Barrier(2)

    def _try_create(did, info: BlobInfo) -> str:
        barrier.wait()
        try:
            with uow_factory.begin(uid) as uow:
                uow.documents.create(
                    ctx,
                    NewDocument(
                        id=did,
                        workspace_id=ws_id,
                        folder_id=None,
                        uploaded_by=uid,
                        filename=f"{did}.txt",
                        format="txt",
                        blob=info,
                    ),
                    limits,
                )
                uow.commit()
            return "ok"
        except QuotaExceeded:
            return "quota"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_try_create, (d1, d2), infos))
    assert sorted(results) == ["ok", "quota"]

    # Проверяем DOCUMENT_GONE, если документ удалён до publish_run
    created_id = d1 if results[0] == "ok" else d2
    run_id = uuid4()
    lease_token = uuid4()
    with uow_factory.begin_service() as uow:
        jid = uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status = 'running', lease_token = :tok, "
                "lease_until = :lu, attempts = 1 WHERE document_id = :doc_id RETURNING id"
            ),
            {"tok": lease_token, "lu": now + timedelta(minutes=5), "doc_id": created_id},
        ).scalar_one()
        uow.commit()

    with uow_factory.begin(uid) as uow:
        uow.documents.soft_delete(ctx, created_id)
        uow.commit()

    ext_key = BlobKey(ws_id, created_id, "extracted_text", run_id=run_id)
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, ext_key, ws_id, timedelta(hours=1))
        uow.commit()
    with storage.open_writer(ext_key, max_bytes=1024) as w:
        w.write(b"concurrent doc")
        ext_info = w.finish()

    lease = JobLease(
        job_id=jid,
        kind="process_document",
        lease_token=lease_token,
        attempt=1,
        max_attempts=3,
        lease_until=now + timedelta(minutes=5),
        workspace_id=ws_id,
        document_id=created_id,
        payload={"mode": "initial"},
    )
    with uow_factory.begin_service() as uow:
        outcome = uow.processing.publish_run(
            uow,
            lease,
            ProcessingRunResult(
                run_id=run_id,
                result=_make_result(created_id, "concurrent doc"),
                extracted_text_blob=ext_info,
                embeddings={},
                stats={},
            ),
        )
        uow.commit()
    assert outcome.value == "document_gone"


def test_filename_case_insensitive_sort_and_delete_vs_publish_race(
    uow_factory: UnitOfWorkFactory, tmp_path: Path
) -> None:
    uid = uuid4()
    ws_id = uuid4()
    now = datetime.now(UTC)

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws_id,
            email=f"a2-sort-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Сортировка",
            now=now,
        )
        uow.commit()

    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")
    storage = LocalBlobStorage(tmp_path)
    limits = DocumentLimits(max_documents=10, max_storage_bytes=102400)

    names = ["Beta.txt", "alpha.txt", "gamma.txt"]
    doc_ids = [uuid4() for _ in names]
    for did, name in zip(doc_ids, names, strict=True):
        key = BlobKey(ws_id, did, "original")
        with uow_factory.begin(uid) as uow:
            uow.blobs.reserve(uow, key, ws_id, timedelta(hours=1))
            uow.commit()
        with storage.open_writer(key, max_bytes=1024) as w:
            w.write(b"text")
            info = w.finish()
        with uow_factory.begin(uid) as uow:
            uow.documents.create(
                ctx,
                NewDocument(
                    id=did,
                    workspace_id=ws_id,
                    folder_id=None,
                    uploaded_by=uid,
                    filename=name,
                    format="txt",
                    blob=info,
                ),
                limits,
            )
            uow.commit()

    # Проверка сортировки lower(filename) ASC с курсором
    with uow_factory.begin(uid) as uow:
        p1 = uow.documents.list(ctx, DocumentQuery(sort="filename", order="asc", limit=2))
        assert [d.filename for d in p1.items] == ["alpha.txt", "Beta.txt"]
        assert p1.next_key is not None and p1.next_key.sort_value == "beta.txt"
        p2 = uow.documents.list(
            ctx, DocumentQuery(sort="filename", order="asc", limit=2, after=p1.next_key)
        )
        assert [d.filename for d in p2.items] == ["gamma.txt"]

    # Конкурентный вызов soft_delete и publish_run на одном документе -> без deadlock
    target_id = doc_ids[0]
    run_id = uuid4()
    tok = uuid4()
    with uow_factory.begin_service() as uow:
        jid = uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status = 'running', lease_token = :tok, "
                "lease_until = :lu, attempts = 1 WHERE document_id = :doc_id RETURNING id"
            ),
            {"tok": tok, "lu": now + timedelta(minutes=10), "doc_id": target_id},
        ).scalar_one()
        uow.commit()

    ext_key = BlobKey(ws_id, target_id, "extracted_text", run_id=run_id)
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, ext_key, ws_id, timedelta(hours=1))
        uow.commit()
    with storage.open_writer(ext_key, max_bytes=1024) as w:
        w.write(b"text")
        ext_info = w.finish()

    lease = JobLease(
        job_id=jid,
        kind="process_document",
        lease_token=tok,
        attempt=1,
        max_attempts=3,
        lease_until=now + timedelta(minutes=10),
        workspace_id=ws_id,
        document_id=target_id,
        payload={"mode": "initial"},
    )
    payload = ProcessingRunResult(
        run_id=run_id,
        result=_make_result(target_id, "text"),
        extracted_text_blob=ext_info,
        embeddings={},
        stats={},
    )
    barrier = Barrier(2)

    def _do_delete() -> str:
        barrier.wait()
        with uow_factory.begin(uid) as uow:
            uow.documents.soft_delete(ctx, target_id)
            uow.commit()
        return "deleted"

    def _do_publish() -> str:
        barrier.wait()
        with uow_factory.begin_service() as uow:
            res = uow.processing.publish_run(uow, lease, payload)
            uow.commit()
            return res.value

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_del = pool.submit(_do_delete)
        f_pub = pool.submit(_do_publish)
        assert f_del.result() == "deleted"
        assert f_pub.result() in ("published", "document_gone")


def test_failed_directory_sync_leaves_recoverable_pending_blob(
    uow_factory: UnitOfWorkFactory, tmp_path: Path, monkeypatch
) -> None:
    import errno

    from app.repositories.gc import BlobGarbageCollector

    storage = LocalBlobStorage(tmp_path)
    workspace, document = uuid4(), uuid4()
    key = BlobKey(workspace, document, "original")
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, key, workspace, timedelta(hours=1))
        uow.commit()

    def fail(_directory):
        raise PermissionError(errno.EACCES, "test")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "_fsync_dir", fail)
        with pytest.raises(StorageUnavailable), storage.open_writer(key, 1024) as writer:
            writer.write(b"test")
            writer.finish()
    assert (tmp_path / key.path()).exists()
    with uow_factory.begin_service() as uow:
        assert (
            uow.conn.execute(
                text("SELECT state FROM findocs.blob_objects WHERE storage_key=:key"),
                {"key": key.path()},
            ).scalar_one()
            == "pending"
        )
        uow.conn.execute(
            text(
                "UPDATE findocs.blob_objects SET not_before=now()-interval '1 second' "
                "WHERE storage_key=:key"
            ),
            {"key": key.path()},
        )
        uow.commit()
    BlobGarbageCollector().cleanup_batch(uow_factory, storage)
    assert not (tmp_path / key.path()).exists()

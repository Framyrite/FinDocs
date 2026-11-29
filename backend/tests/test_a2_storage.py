from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.blobs import BlobKey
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
    app_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    worker_url = os.environ.get("FINDOCS_TEST_WORKER_DATABASE_URL")
    if not app_url or not worker_url:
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

    doc2_id = uuid4()
    doc2_key = BlobKey(ws_id, doc2_id, "original")
    with uow_factory.begin(uid) as uow:
        uow.blobs.reserve(uow, doc2_key, ws_id, timedelta(hours=1))
        uow.commit()
    with storage.open_writer(doc2_key, max_bytes=1024) as w:
        w.write(b"second")
        doc2_info = w.finish()
    with pytest.raises(QuotaExceeded), uow_factory.begin(uid) as uow:
        uow.documents.create(
            ctx,
            NewDocument(
                id=doc2_id,
                workspace_id=ws_id,
                folder_id=None,
                uploaded_by=uid,
                filename="second.txt",
                format="txt",
                blob=doc2_info,
            ),
            limits,
        )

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
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, ext_key, ws_id, timedelta(hours=1))
        uow.commit()
    with storage.open_writer(ext_key, max_bytes=4096) as w:
        w.write(raw_text.encode("utf-8"))
        ext_info = w.finish()

    result = ProcessingResult(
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
    run_payload = ProcessingRunResult(
        run_id=run_id,
        result=result,
        extracted_text_blob=ext_info,
        embeddings={},
        stats={"blocks": 1, "chunks": 1},
    )

    with pytest.raises(LeaseLost), uow_factory.begin_service() as uow:
        uow.processing.publish_run(uow, bad_lease, run_payload)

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
    with uow_factory.begin_service() as uow:
        outcome = uow.processing.publish_run(uow, good_lease, run_payload)
        uow.commit()
    assert outcome.value == "published"

    with uow_factory.begin(uid) as uow:
        ready_doc = uow.documents.get(ctx, doc_id)
        assert ready_doc.status == "ready"
        assert ready_doc.active_run_id == run_id
        uow.documents.soft_delete(ctx, doc_id)
        uow.commit()

    with pytest.raises(NotFound), uow_factory.begin(uid) as uow:
        uow.documents.get(ctx, doc_id)

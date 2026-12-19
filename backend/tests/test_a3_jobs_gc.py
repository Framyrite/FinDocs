from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from queue_isolation import isolate_existing_jobs
from sqlalchemy import text

from app.domain.blobs import BlobKey
from app.domain.documents import ProcessingRunResult
from app.domain.exceptions import ConflictError, LeaseLost
from app.domain.processing import Anchor, ExtractedBlock, ExtractedChunk, ProcessingResult
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.gc import BlobGarbageCollector
from app.repositories.uow import UnitOfWorkFactory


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


def test_worker_claim_skips_preexisting_job_without_cancelling_it(uow_factory):
    old_id, own_id = uuid4(), uuid4()
    insert = text("""
        INSERT INTO findocs.jobs (id, kind, dedup_key, run_after)
        VALUES (:id, 'purge_workspace', :key, :due)
    """)
    due = datetime.now(UTC) - timedelta(minutes=1)
    with uow_factory.begin_service() as uow:
        engine = uow.conn.engine
        uow.conn.execute(insert, {"id": old_id, "key": str(old_id), "due": due - timedelta(days=1)})
        uow.commit()
    try:
        with isolate_existing_jobs(engine):
            with engine.begin() as conn:
                conn.execute(insert, {"id": own_id, "key": str(own_id), "due": due})
            with uow_factory.begin_service() as uow:
                lease = uow.jobs.claim("isolation-test", frozenset({"purge_workspace"}))
                assert lease is not None and lease.job_id == own_id
        with engine.begin() as conn:
            row = conn.execute(
                text("SELECT status, attempts FROM findocs.jobs WHERE id=:id FOR UPDATE NOWAIT"),
                {"id": old_id},
            ).one()
            assert tuple(row) == ("queued", 0)
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM findocs.jobs WHERE id IN (:old, :own)"),
                {"old": old_id, "own": own_id},
            )


@pytest.mark.usefixtures("isolated_worker_queue")
def test_job_queue_claim_heartbeat_cancel_reap_and_fencing(
    uow_factory: UnitOfWorkFactory, tmp_path: Path
) -> None:
    dedup = f"test-job:{uuid4().hex}"
    ws_id = uuid4()
    doc_id = uuid4()

    with uow_factory.begin_service() as uow:
        jid = uow.jobs.enqueue(
            uow,
            "purge_workspace",
            dedup,
            workspace_id=ws_id,
            document_id=None,
            payload={"reason": "test"},
        )
        max_att = uow.conn.execute(
            text("SELECT max_attempts FROM findocs.jobs WHERE id = :jid"), {"jid": jid}
        ).scalar_one()
        assert max_att == 5
        uow.commit()

    with pytest.raises(ConflictError) as exc_info, uow_factory.begin_service() as uow:
        uow.jobs.enqueue(uow, "purge_workspace", dedup, workspace_id=ws_id, document_id=None)
    assert exc_info.value.code == "document_processing"

    with uow_factory.begin_service() as uow:
        lease1 = uow.jobs.claim("worker-1", frozenset({"purge_workspace"}))
        assert lease1 is not None and lease1.job_id == jid
        assert (lease1.lease_until - datetime.now(UTC)) > timedelta(minutes=9)
        assert uow.jobs.heartbeat(lease1) is True

        # Просрочиваем аренду -> reap_expired возвращает в queued
        uow.conn.execute(
            text("UPDATE findocs.jobs SET lease_until = :past WHERE id = :jid"),
            {"past": datetime.now(UTC) - timedelta(seconds=10), "jid": jid},
        )
        uow.commit()

    with uow_factory.begin_service() as uow:
        reaped = uow.jobs.reap_expired(limit=100)
        assert reaped >= 1
        uow.conn.execute(
            text("UPDATE findocs.jobs SET run_after = :past WHERE id = :jid"),
            {"past": datetime.now(UTC) - timedelta(seconds=1), "jid": jid},
        )
        uow.commit()

    # Второй worker захватывает задачу -> lease1 больше не работает
    with uow_factory.begin_service() as uow:
        lease2 = uow.jobs.claim("worker-2", frozenset({"purge_workspace"}))
        assert lease2 is not None and lease2.job_id == jid
        assert lease2.lease_token != lease1.lease_token
        assert uow.jobs.heartbeat(lease1) is False

        # Проверяем heartbeat при cancel_requested = true
        assert uow.jobs.heartbeat(lease2) is True
        uow.conn.execute(
            text("UPDATE findocs.jobs SET cancel_requested = true WHERE id = :jid"),
            {"jid": jid},
        )
        uow.commit()

    with uow_factory.begin_service() as uow:
        assert uow.jobs.heartbeat(lease2) is False
        # Истекаем аренду при cancel_requested=true -> reap_expired переводит в cancelled
        uow.conn.execute(
            text("UPDATE findocs.jobs SET lease_until = :past WHERE id = :jid"),
            {"past": datetime.now(UTC) - timedelta(seconds=10), "jid": jid},
        )
        uow.commit()

    with uow_factory.begin_service() as uow:
        uow.jobs.reap_expired(limit=100)
        st = uow.conn.execute(
            text("SELECT status FROM findocs.jobs WHERE id = :jid"), {"jid": jid}
        ).scalar_one()
        assert st == "cancelled"
        assert uow.jobs.claim("worker-3", frozenset({"purge_workspace"})) is None

    # Проверяем, что старый lease1 получает LeaseLost при publish_run
    storage = LocalBlobStorage(tmp_path)
    ext_key = BlobKey(ws_id, doc_id, "extracted_text", run_id=uuid4())
    with storage.open_writer(ext_key, max_bytes=128) as w:
        w.write(b"abc")
        ext_info = w.finish()
    res = ProcessingResult(
        document_id=doc_id,
        format="txt",
        extracted_text="abc",
        blocks=(
            ExtractedBlock(
                position=0,
                block_type="text",
                content="abc",
                start_char=0,
                end_char=3,
                anchor=Anchor(kind="txt"),
            ),
        ),
        chunks=(
            ExtractedChunk(
                position=0,
                block_position=0,
                content="abc",
                start_char=0,
                end_char=3,
                token_count=1,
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
    with pytest.raises(LeaseLost), uow_factory.begin_service() as uow:
        uow.processing.publish_run(
            uow,
            lease1,
            ProcessingRunResult(
                run_id=ext_key.run_id,
                result=res,
                extracted_text_blob=ext_info,
                embeddings={},
                stats={},
            ),
        )

    with uow_factory.begin_service() as uow:
        uow.conn.execute(text("DELETE FROM findocs.jobs WHERE id = :jid"), {"jid": jid})
        uow.commit()


def test_blob_gc_pause_specific_file_and_tmp_cleanup(
    uow_factory: UnitOfWorkFactory, tmp_path: Path
) -> None:
    storage = LocalBlobStorage(tmp_path)
    ws_id = uuid4()
    doc_id = uuid4()
    key = BlobKey(ws_id, doc_id, "original")

    with storage.open_writer(key, max_bytes=100) as w:
        w.write(b"orphan-blob")
        w.finish()
    disk_path = tmp_path / key.path()
    assert disk_path.exists()

    # Старый файл в _tmp старше 24 часов
    tmp_dir = tmp_path / "_tmp"
    tmp_dir.mkdir(exist_ok=True)
    stale_tmp = tmp_dir / "stale.part"
    stale_tmp.write_bytes(b"old")
    old_ts = (datetime.now(UTC) - timedelta(hours=25)).timestamp()
    os.utime(stale_tmp, (old_ts, old_ts))

    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, key, ws_id, timedelta(seconds=-10))
        uow.audit.add(
            actor_user_id=None,
            workspace_id=ws_id,
            action="document.uploaded",
            target_type="document",
            target_id=doc_id,
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.maintenance_flags (name, until, set_by) "
                "VALUES ('gc_paused', :until, 'pytest') "
                "ON CONFLICT (name) DO UPDATE SET until = :until"
            ),
            {"until": datetime.now(UTC) + timedelta(minutes=5)},
        )
        uow.commit()

    gc = BlobGarbageCollector()
    assert gc.cleanup_batch(uow_factory, storage) == 0
    assert disk_path.exists()
    assert stale_tmp.exists()

    with uow_factory.begin_service() as uow:
        uow.conn.execute(text("DELETE FROM findocs.maintenance_flags WHERE name = 'gc_paused'"))
        uow.commit()

    gc.cleanup_batch(uow_factory, storage)
    assert not disk_path.exists()
    assert not stale_tmp.exists()
    with uow_factory.begin_service() as uow:
        row = uow.conn.execute(
            text("SELECT 1 FROM findocs.blob_objects WHERE storage_key = :k"),
            {"k": key.path()},
        ).one_or_none()
        assert row is None

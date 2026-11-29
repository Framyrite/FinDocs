from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.blobs import BlobKey
from app.domain.exceptions import ConflictError
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.gc import BlobGarbageCollector
from app.repositories.uow import UnitOfWorkFactory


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


def test_job_queue_claim_heartbeat_reap_and_dedup(uow_factory: UnitOfWorkFactory) -> None:
    dedup = f"test-job:{uuid4().hex}"
    ws_id = uuid4()
    doc_id = uuid4()

    with uow_factory.begin_service() as uow:
        jid = uow.jobs.enqueue(
            uow,
            "purge_document",
            dedup,
            workspace_id=ws_id,
            document_id=doc_id,
            payload={"reason": "test"},
        )
        uow.commit()

    # Дубликат активной задачи -> ConflictError(document_processing)
    with pytest.raises(ConflictError) as exc_info, uow_factory.begin_service() as uow:
        uow.jobs.enqueue(
            uow,
            "purge_document",
            dedup,
            workspace_id=ws_id,
            document_id=doc_id,
        )
    assert exc_info.value.code == "document_processing"

    with uow_factory.begin_service() as uow:
        lease = uow.jobs.claim("worker-test-1", frozenset({"purge_document"}))
        assert lease is not None
        if lease.job_id == jid:
            assert uow.jobs.heartbeat(lease) is True

        # Имитируем просроченную аренду конкретной задачи jid и проверяем reap_expired
        uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status = 'running', lease_token = :tok, "
                "lease_until = :past, attempts = 1, max_attempts = 2 WHERE id = :jid"
            ),
            {"tok": uuid4(), "past": datetime.now(UTC) - timedelta(minutes=1), "jid": jid},
        )
        uow.commit()

    with uow_factory.begin_service() as uow:
        reaped = uow.jobs.reap_expired(limit=100)
        assert reaped >= 1
        row = uow.conn.execute(
            text("SELECT status, last_error_code FROM findocs.jobs WHERE id = :jid"),
            {"jid": jid},
        ).one()
        assert row.status == "queued"
        assert row.last_error_code == "lease_expired"
        uow.conn.execute(text("DELETE FROM findocs.jobs WHERE id = :jid"), {"jid": jid})
        uow.commit()


def test_blob_gc_pause_and_audit(uow_factory: UnitOfWorkFactory, tmp_path: Path) -> None:
    storage = LocalBlobStorage(tmp_path)
    ws_id = uuid4()
    doc_id = uuid4()
    key = BlobKey(ws_id, doc_id, "original")

    with storage.open_writer(key, max_bytes=100) as w:
        w.write(b"orphan-blob")
        w.finish()

    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, key, ws_id, timedelta(seconds=-10))
        uow.audit.add(
            actor_user_id=None,
            workspace_id=ws_id,
            action="document.uploaded",
            target_type="document",
            target_id=doc_id,
        )
        # Ставим gc_paused -> GC ничего не должен удалять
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

    with uow_factory.begin_service() as uow:
        uow.conn.execute(text("DELETE FROM findocs.maintenance_flags WHERE name = 'gc_paused'"))
        uow.commit()

    deleted = gc.cleanup_batch(uow_factory, storage)
    assert deleted >= 1

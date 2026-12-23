"""PostgreSQL integration tests for GC pause fencing and snapshot leases."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.repositories.db import create_db_engine
from app.repositories.recovery_pause import PauseMixin

WORKER_DSN = os.getenv("FINDOCS_TEST_WORKER_DATABASE_URL")
pytestmark = pytest.mark.skipif(not WORKER_DSN, reason="PostgreSQL worker test DSN required")


class Recovery(PauseMixin):
    def __init__(self, engine):
        self.engine = engine


@pytest.fixture
def recovery():
    engine = create_db_engine(WORKER_DSN)
    with engine.begin() as conn:
        existing = conn.execute(
            text(
                "SELECT 1 FROM findocs.maintenance_flags WHERE name = 'gc_paused' "
                "AND until > clock_timestamp()"
            )
        ).first()
        if existing:
            pytest.skip("active GC pause belongs to another operation")
    try:
        yield Recovery(engine)
    finally:
        engine.dispose()


def test_fence_renew_release_and_expiry(recovery):
    first = recovery.pause_gc(uuid4(), 60)
    renewed = recovery.renew(first, 120)
    assert renewed.fence == first.fence
    assert renewed.until > first.until
    with recovery.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE findocs.maintenance_flags SET until = "
                "clock_timestamp() - interval '1 second' "
                "WHERE name = 'gc_paused' AND fence = :fence"
            ),
            {"fence": first.fence},
        )
    second = recovery.pause_gc(uuid4(), 60)
    try:
        assert second.fence > first.fence
        assert not recovery.release(first)
        with pytest.raises(RuntimeError, match="lease lost"):
            recovery.renew(first, 60)
    finally:
        assert recovery.release(second)


def test_pause_waits_for_inflight_gc(recovery):
    entered = Event()
    with recovery.engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("SELECT pg_advisory_xact_lock_shared(1178870867, 1)"))

        def pause():
            entered.set()
            return recovery.pause_gc(uuid4(), 60)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(pause)
            assert entered.wait(5)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.2)
            transaction.commit()
            token = future.result(timeout=5)
    assert recovery.release(token)


def test_snapshot_detects_lease_loss(recovery):
    pause = recovery.pause_gc(uuid4(), 60)
    with pytest.raises(RuntimeError, match="lease lost"), recovery.hold_snapshot(pause) as snapshot:
        assert snapshot.exported_id
        assert snapshot.db_snapshot
        with recovery.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE findocs.maintenance_flags SET until = "
                    "clock_timestamp() - interval '1 second' "
                    "WHERE name = 'gc_paused' AND fence = :fence"
                ),
                {"fence": pause.fence},
            )
    assert not recovery.release(pause)

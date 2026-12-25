from uuid import uuid4

import test_a3_jobs_gc as storage_tests
from sqlalchemy import text

uow_factory = storage_tests.uow_factory


def test_queue_metrics(uow_factory):
    with uow_factory.begin_service() as uow:
        before = uow.monitoring.queue_stats()
        for status, delay, code in [
            ("queued", 600, "processing_failed"),
            ("failed", 0, "lease_expired"),
            ("failed", 0, "private-file-name"),
            ("failed", 0, None),
            ("cancelled", 0, "lease_expired"),
        ]:
            uow.conn.execute(
                text("""
                INSERT INTO findocs.jobs(id,kind,dedup_key,status,run_after,last_error_code)
                VALUES (:id,'process_document',:key,:status,
                    statement_timestamp()+make_interval(secs=>:delay),:code)
            """),
                {
                    "id": uuid4(),
                    "key": str(uuid4()),
                    "status": status,
                    "delay": delay,
                    "code": code,
                },
            )
        stats = uow.monitoring.queue_stats()
        assert stats.depth == before.depth + 1
        if before.depth == 0:
            assert stats.oldest_wait_seconds == 0
        expected = dict(before.failed_by_code)
        for label, n in [("lease_expired", 1), ("unknown", 2)]:
            expected[label] = expected.get(label, 0) + n
        assert stats.failed_by_code == expected
        uow.conn.execute(
            text("""
            INSERT INTO findocs.jobs(id,kind,dedup_key,run_after)
            VALUES (:id,'process_document',:key,statement_timestamp()-interval '30 seconds')
        """),
            {"id": uuid4(), "key": str(uuid4())},
        )
        assert uow.monitoring.queue_stats().oldest_wait_seconds >= 30

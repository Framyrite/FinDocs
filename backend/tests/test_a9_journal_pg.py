"""PostgreSQL journal tests; run only against a disposable migrated database."""

import os
from uuid import uuid4

import pytest
import test_a5_chats_scope as storage_tests
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.domain.recovery import Snapshot
from app.repositories.recovery_journal import (
    _event_from_row,
    event_batch_sha256,
    event_sha256,
    inventory_sha256,
)

uow_factory = storage_tests.uow_factory
pytestmark = pytest.mark.skipif(
    os.getenv("FINDOCS_A9_DISPOSABLE") != "1", reason="requires disposable PostgreSQL"
)


def insert_event(conn):
    return conn.execute(
        text("""
            INSERT INTO findocs.deletion_journal (entity_type, entity_id, action)
            VALUES ('user', :id, 'anonymized') RETURNING id
        """),
        {"id": uuid4()},
    ).scalar_one()


def test_source_receipt_snapshot_and_late_commit(uow_factory):
    ids = []
    try:
        with uow_factory.begin_service() as early:
            first = insert_event(early.conn)
            ids.append(first)
            with uow_factory.begin_service() as later:
                second = insert_event(later.conn)
                ids.append(second)
                later.commit()
            with uow_factory.begin_service() as export:
                pending = export.recovery.list_unexported(100000)
                event = next(e for e in pending if e.id == second)
                assert not any(e.id == first for e in pending)
                assert event.txid is not None
                with pytest.raises(ValueError, match="receipt"):
                    export.recovery.mark_exported([second], "0" * 64)
                assert export.recovery.mark_exported([second], event_batch_sha256([event])) == 1
                assert export.recovery.mark_exported([second], event_batch_sha256([event])) == 0
                export.commit()
            early.commit()
        with uow_factory.begin_service() as export:
            pending = export.recovery.list_unexported(100000)
            late = next(e for e in pending if e.id == first)
            assert first < second
            assert late.source_id == event.source_id
            assert export.recovery.mark_exported([first], event_batch_sha256([late])) == 1
            export.commit()
        engine = uow_factory._worker_engine
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as holder:  # noqa: SIM117
            with holder.begin():
                holder.exec_driver_sql("SET TRANSACTION READ ONLY")
                row = holder.execute(
                    text("""
                    SELECT pg_export_snapshot() AS token, pg_current_snapshot()::text AS snap,
                           clock_timestamp() AS ts
                """)
                ).one()
                snapshot = Snapshot(row.token, row.snap, row.ts)
                rows = holder.execute(
                    text("""
                    SELECT source_id, id, txid::text AS txid, entity_type, entity_id,
                           workspace_id, action, entity_version, occurred_at, details
                      FROM findocs.deletion_journal
                     WHERE source_id = (SELECT source_id FROM findocs.recovery_source)
                """)
                ).mappings()
                inventory = {r["id"]: event_sha256(_event_from_row(r)) for r in rows}
                with uow_factory.begin_service() as service:
                    checkpoint = service.recovery.verify_export(snapshot, inventory)
                    assert checkpoint.source_id == event.source_id
                    assert checkpoint.inventory_sha256 == inventory_sha256(inventory)
                    assert checkpoint.count == len(inventory)
                    assert first in inventory and second in inventory
                    inventory[second] = "0" * 64
                    with pytest.raises(ValueError, match="inventory mismatch"):
                        service.recovery.verify_export(snapshot, inventory)
        with uow_factory.begin_service() as service:
            new_source = service.recovery.rotate_source()
            assert new_source != event.source_id
            service.commit()
        with uow_factory.begin_service() as service:
            third = insert_event(service.conn)
            ids.append(third)
            current = next(e for e in service.recovery.list_unexported(100000) if e.id == third)
            assert current.source_id == new_source
            service.commit()
    finally:
        with uow_factory.begin_service() as service:
            service.conn.execute(
                text("DELETE FROM findocs.deletion_journal WHERE id = ANY(:ids)"), {"ids": ids}
            )
            service.commit()


def test_rotation_waits_for_inflight_insert(uow_factory):
    with uow_factory.begin_service() as writer:
        insert_event(writer.conn)
        with uow_factory.begin_service() as rotator:
            rotator.conn.execute(text("SET LOCAL lock_timeout = '100ms'"))
            with pytest.raises(DBAPIError, match="lock timeout"):
                rotator.recovery.rotate_source()

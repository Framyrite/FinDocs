"""Integration tests for recovery replay on a closed PostgreSQL instance."""

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.recovery import Checkpoint, Event
from app.repositories.db import create_db_engine
from app.repositories.recovery_journal import event_sha256, inventory_sha256
from app.repositories.uow import UnitOfWorkFactory

pytestmark = pytest.mark.skipif(
    os.getenv("FINDOCS_REQUIRE_DB_TESTS") != "1", reason="DB integration tests disabled"
)


@pytest.fixture
def scenario():
    app = create_db_engine(os.environ["FINDOCS_TEST_APP_DATABASE_URL"])
    worker = create_db_engine(os.environ["FINDOCS_TEST_WORKER_DATABASE_URL"])
    factory = UnitOfWorkFactory(app, worker)
    user, workspace, document = uuid4(), uuid4(), uuid4()
    key = f"ws/{workspace}/doc/{document}/original"
    with factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=user,
            workspace_id=uuid4(),
            email=f"{user}@example.com",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(user.bytes).digest(),
            display_name="User",
        )
        uow.commit()
    with factory.begin_service() as uow:
        uow.conn.execute(
            text("""
            INSERT INTO findocs.workspaces (id, name, kind, created_by)
            VALUES (:ws, 'Replay', 'shared', :user)
        """),
            {"ws": workspace, "user": user},
        )
        uow.conn.execute(
            text("""
            INSERT INTO findocs.workspace_members (workspace_id, user_id, role)
            VALUES (:ws, :user, 'owner')
        """),
            {"ws": workspace, "user": user},
        )
        uow.conn.execute(
            text("""
            INSERT INTO findocs.workspace_usage (workspace_id, document_count, storage_bytes)
            VALUES (:ws, 1, 128)
        """),
            {"ws": workspace},
        )
        uow.conn.execute(
            text("""
            INSERT INTO findocs.blob_objects
                (storage_key, workspace_id, kind, state, size_bytes, sha256)
            VALUES (:key, :ws, 'original', 'committed', 128, :sha)
        """),
            {"key": key, "ws": workspace, "sha": bytes(32)},
        )
        uow.conn.execute(
            text("""
            INSERT INTO findocs.documents
                (id, workspace_id, uploaded_by, filename, format, size_bytes, sha256, storage_key)
            VALUES (:doc, :ws, :user, 'test.pdf', 'pdf', 128, :sha, :key)
        """),
            {"doc": document, "ws": workspace, "user": user, "sha": bytes(32), "key": key},
        )
        uow.commit()
    with factory.begin_service() as uow:
        snapshot = uow.conn.execute(text("SELECT pg_current_snapshot()::text")).scalar_one()
        source = uow.recovery.source_id
    try:
        yield factory, source, snapshot, workspace, document
    finally:
        app.dispose()
        worker.dispose()


def make_event(scenario, entity_type, entity_id, action, version, details=None, event_id=None):
    factory, source, _, workspace, _ = scenario
    with factory.begin_service() as uow:
        txid = int(uow.conn.execute(text("SELECT pg_current_xact_id()::text")).scalar_one())
        uow.commit()
    event_id = event_id or (uuid4().int % (2**62) + 1)
    return Event(
        source,
        event_id,
        txid,
        entity_type,
        entity_id,
        workspace,
        action,
        version,
        datetime.now(UTC),
        details or {},
    )


def checkpoint(scenario, events):
    factory, source, _, _, _ = scenario
    with factory.begin_service() as uow:
        snapshot = uow.conn.execute(text("SELECT pg_current_snapshot()::text")).scalar_one()
    hashes = {event.id: event_sha256(event) for event in events}
    return Checkpoint(source, snapshot, datetime.now(UTC), len(events), inventory_sha256(hashes))


def replay(scenario, events, point=None):
    factory, _, snapshot, _, _ = scenario
    with factory.begin_service() as uow:
        result = uow.recovery.replay(snapshot, point or checkpoint(scenario, events), events)
        uow.commit()
    return result


def workspace_state(scenario):
    factory, _, _, workspace, _ = scenario
    with factory.begin_service() as uow:
        return uow.conn.execute(
            text("""
            SELECT status, version, delete_after FROM findocs.workspaces WHERE id = :ws
        """),
            {"ws": workspace},
        ).one()


def test_checkpoint_mismatch_does_not_change_state(scenario):
    _, _, _, ws, _ = scenario
    event = make_event(scenario, "workspace", ws, "restored", 2)
    point = replace(checkpoint(scenario, [event]), inventory_sha256="0" * 64)
    with pytest.raises(ValueError):
        replay(scenario, [event], point)
    assert workspace_state(scenario).version == 1


def test_pending_then_restore_and_replay_is_idempotent(scenario):
    _, _, _, ws, _ = scenario
    due = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
    pending = make_event(
        scenario,
        "workspace",
        ws,
        "pending_deletion",
        2,
        {"delete_after": due.isoformat().replace("+00:00", "Z")},
    )
    replay(scenario, [pending])
    assert workspace_state(scenario) == ("pending_deletion", 2, due)
    replay(scenario, [pending])
    assert workspace_state(scenario) == ("pending_deletion", 2, due)
    restored = make_event(scenario, "workspace", ws, "restored", 3)
    replay(scenario, [pending, restored])
    assert workspace_state(scenario) == ("active", 3, None)
    replay(scenario, [pending, restored])
    assert workspace_state(scenario) == ("active", 3, None)


def test_document_deletion_schedules_purge_once(scenario):
    factory, _, _, _, doc = scenario
    event = make_event(scenario, "document", doc, "soft_deleted", 2)
    point = checkpoint(scenario, [event])
    with pytest.raises(ValueError, match="conflicting duplicate"):
        replay(scenario, [event, replace(event, entity_version=4)], point)
    assert replay(scenario, [event, event], point) == 1
    assert replay(scenario, [event]) == 0
    with factory.begin_service() as uow:
        deleted = uow.conn.execute(
            text("SELECT deleted_at FROM findocs.documents WHERE id = :doc"), {"doc": doc}
        ).scalar_one()
        jobs = uow.conn.execute(
            text("""
            SELECT count(*) FROM findocs.jobs WHERE document_id = :doc
            AND kind = 'purge_document' AND status IN ('queued', 'running')
        """),
            {"doc": doc},
        ).scalar_one()
    assert deleted is not None
    assert jobs == 1


def test_conflicting_versions_roll_back_entire_batch(scenario):
    factory, _, _, ws, doc = scenario
    due = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    document = make_event(scenario, "document", doc, "soft_deleted", 2)
    pending = make_event(scenario, "workspace", ws, "pending_deletion", 2, {"delete_after": due})
    restored = make_event(scenario, "workspace", ws, "restored", 2)
    with pytest.raises((ValueError, RuntimeError)):
        replay(scenario, [document, pending, restored])
    with factory.begin_service() as uow:
        deleted = uow.conn.execute(
            text("SELECT deleted_at FROM findocs.documents WHERE id = :doc"), {"doc": doc}
        ).scalar_one()
    assert deleted is None
    assert workspace_state(scenario).version == 1


def test_caller_rollback_reverts_replay(scenario):
    factory, _, snapshot, ws, _ = scenario
    due = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    event = make_event(scenario, "workspace", ws, "pending_deletion", 2, {"delete_after": due})
    point = checkpoint(scenario, [event])
    with pytest.raises(RuntimeError, match="abort transaction"), factory.begin_service() as uow:
        uow.recovery.replay(snapshot, point, [event])
        raise RuntimeError("abort transaction")
    assert workspace_state(scenario) == ("active", 1, None)
    replay(scenario, [event], point)
    assert workspace_state(scenario).version == 2


def test_snapshot_visible_event_and_manual_review(scenario):
    factory, _, _, ws, doc = scenario
    event = make_event(scenario, "document", doc, "soft_deleted", 2)
    point = checkpoint(scenario, [event])
    with factory.begin_service() as u:
        assert u.recovery.replay(point.snapshot, point, [event]) == 0
        assert (
            u.conn.scalar(
                text("SELECT deleted_at FROM findocs.documents WHERE id=:doc"), {"doc": doc}
            )
            is None
        )
    with pytest.raises(ValueError, match="manual"):
        replay(scenario, [replace(event, txid=None)])
    with pytest.raises(ValueError, match="ambiguous"):
        replay(scenario, [make_event(scenario, "workspace", ws, "restored", None)])


@pytest.mark.parametrize("action", ["purged", "pending_deletion"])
def test_expired_or_purged_workspace_leaves_gc_work(scenario, action):
    factory, _, _, ws, _ = scenario
    due = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    event = make_event(scenario, "workspace", ws, action, 3, {"delete_after": due})
    assert replay(scenario, [event]) == 1
    assert replay(scenario, [event]) == 0
    with factory.begin_service() as u:
        assert not u.conn.scalar(
            text("SELECT count(*) FROM findocs.workspaces WHERE id=:ws"), {"ws": ws}
        )
        assert (
            u.conn.scalar(
                text("SELECT state FROM findocs.blob_objects WHERE workspace_id=:ws"), {"ws": ws}
            )
            == "deleting"
        )


def test_revoke_membership_and_anonymize_without_reexport(scenario):
    factory, _, _, ws, _ = scenario
    uid, personal, chat, other = (uuid4() for _ in range(4))
    with factory.begin() as u:
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=personal,
            email=f"{uid}@example.com",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="User",
        )
        u.commit()
    with factory.begin_service() as u:
        u.conn.execute(
            text("""
            INSERT INTO findocs.workspace_members(workspace_id,user_id,role)
            VALUES (:ws,:uid,'viewer')
        """),
            {"ws": ws, "uid": uid},
        )
        u.conn.execute(
            text("""
            INSERT INTO findocs.chats(id,workspace_id,owner_id)
            VALUES (:chat,:ws,:uid),(:other,:personal,:uid)
        """),
            {"ws": ws, "uid": uid, "chat": chat, "other": other, "personal": personal},
        )
        u.commit()
    removed = make_event(scenario, "membership", uid, "removed", None)
    deleted = replace(make_event(scenario, "chat", other, "deleted", 2), workspace_id=personal)
    assert replay(scenario, [removed, deleted]) == 2
    with factory.begin_service() as u:
        assert not u.conn.scalar(
            text("SELECT count(*) FROM findocs.chats WHERE owner_id=:uid"), {"uid": uid}
        )
        assert not u.conn.scalar(
            text("SELECT count(*) FROM findocs.deletion_journal WHERE entity_id IN (:c,:d)"),
            {"c": chat, "d": other},
        )
    anonymized = replace(make_event(scenario, "user", uid, "anonymized", None), workspace_id=None)
    purged = replace(
        make_event(scenario, "workspace", personal, "purged", 3), workspace_id=personal
    )
    assert replay(scenario, [purged, anonymized]) == 2
    with factory.begin_service() as u:
        assert (
            u.conn.scalar(text("SELECT status FROM findocs.users WHERE id=:uid"), {"uid": uid})
            == "deleted"
        )


def test_latest_state_wins_before_expired_purge(scenario):
    _, _, _, ws, _ = scenario
    due = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    pending = make_event(scenario, "workspace", ws, "pending_deletion", 2, {"delete_after": due})
    restored = make_event(scenario, "workspace", ws, "restored", 3)
    assert replay(scenario, [restored, pending]) == 2
    assert workspace_state(scenario) == ("active", 3, None)
    with pytest.raises(ValueError, match="identity reused"):
        replay(scenario, [replace(restored, entity_version=4)])


@pytest.mark.parametrize(
    ("backup", "point"),
    [("10:20:", "10:20:15"), ("10:21:", "10:20:")],
)
def test_checkpoint_must_cover_backup_visibility(scenario, backup, point):
    factory, _, _, _, _ = scenario
    checkpoint_before = replace(checkpoint(scenario, []), snapshot=point)
    with (
        factory.begin_service() as uow,
        pytest.raises(ValueError, match="checkpoint predates backup"),
    ):
        uow.recovery.replay(backup, checkpoint_before, [])


def test_deletion_committed_between_snapshots_is_replayed(scenario):
    factory, _, _, _, doc = scenario
    with factory.begin_service() as deleting:
        xid = int(deleting.conn.scalar(text("SELECT pg_current_xact_id()::text")))
        # Advance xmax on a second connection while the deletion is still in flight.
        event = replace(make_event(scenario, "document", doc, "soft_deleted", 2), txid=xid)
        backup = checkpoint(scenario, []).snapshot
        deleting.commit()
    point = checkpoint(scenario, [event])
    # Reversing the snapshots would silently skip this committed deletion.
    with factory.begin_service() as uow, pytest.raises(ValueError, match="checkpoint predates"):
        uow.recovery.replay(point.snapshot, replace(point, snapshot=backup), [event])
    with factory.begin_service() as uow:
        assert uow.recovery.replay(backup, point, [event]) == 1
        uow.commit()
    with factory.begin_service() as uow:
        assert (
            uow.conn.scalar(
                text("SELECT deleted_at FROM findocs.documents WHERE id=:doc"), {"doc": doc}
            )
            is not None
        )

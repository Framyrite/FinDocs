import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from cryptography.exceptions import InvalidTag

from app.admin.journal import Journal
from app.admin.recovery import backup, read_manifest, restore, retention_plan, verify
from app.domain.recovery import Event, StorageRef
from app.repositories.recovery_journal import event_batch_sha256


def deletion():
    return Event(
        uuid4(), 1, 123, "document", uuid4(), uuid4(), "soft_deleted", 2, datetime.now(UTC), {}
    )


def test_durable_duplicate_and_tamper(tmp_path):
    archive = Journal(tmp_path, b"x" * 32)
    e = deletion()
    for _ in range(2):
        assert archive.append([e]) == event_batch_sha256([e])
    assert archive.events(e.source_id) == {1: e}
    (segment,) = (tmp_path / "deletions").iterdir()
    assert str(e.entity_id) not in segment.read_text()
    with pytest.raises(InvalidTag):
        Journal(tmp_path, b"z" * 32).events(e.source_id)
    with segment.open("ab") as file:
        file.write(b"incomplete")
    with pytest.raises(ValueError):
        archive.events(e.source_id)


def test_manifest_identity(tmp_path):
    archive = Journal(tmp_path, b"x" * 32)
    name = f"{uuid4()}.manifest"
    data = archive.seal({"format": 0}, name)
    (tmp_path / name).write_bytes(data)
    with pytest.raises(ValueError):
        read_manifest(archive, name, "test")
    other = f"{uuid4()}.manifest"
    (tmp_path / other).write_bytes(data)
    with pytest.raises(InvalidTag):
        read_manifest(archive, other, "test")
    with pytest.raises(ValueError):
        restore(archive, {}, "postgresql://localhost/production", tmp_path, "production")


def test_failed_dump_releases_without_publishing(tmp_path, monkeypatch):
    factory = MagicMock()
    rec = factory.begin_service.return_value.__enter__.return_value.recovery
    rec.hold_snapshot.return_value.__enter__.return_value = SimpleNamespace(exported_id="snapshot")

    def fail(*args, **kwargs):
        raise RuntimeError("dump failed")

    monkeypatch.setattr("app.admin.recovery.command", fail)
    archive = Journal(tmp_path, b"x" * 32)
    with pytest.raises(RuntimeError, match="dump failed"):
        backup(factory, "postgresql://localhost/test", tmp_path, archive, "test")
    rec.release.assert_called_once_with(rec.pause_gc.return_value)
    assert not list(tmp_path.glob("*.manifest"))


def test_storage_check_read_only(tmp_path):
    factory = MagicMock()
    u = factory.begin_service.return_value.__enter__.return_value
    u.recovery.storage_refs.return_value = [
        StorageRef(uuid4(), None, "original", "ws/x", 3, "0" * 64, 1)
    ]
    assert verify(factory, tmp_path)["errors"] == ["original_missing"]
    (tmp_path / "ws").mkdir()
    file = tmp_path / "ws/x"
    file.write_bytes(b"abc")
    assert verify(factory, tmp_path)["errors"] == ["original_corrupt"]
    assert verify(factory, tmp_path, repair=True)["errors"] == ["original_corrupt"]
    u.recovery.mark_original_missing.assert_not_called()
    assert file.read_bytes() == b"abc"
    u.commit.assert_not_called()


def test_envelope_rejects_bad_version(tmp_path):
    archive = Journal(tmp_path, b"a" * 32)
    envelope = json.loads(archive.seal({}, "x"))
    with pytest.raises(ValueError):
        archive.read(json.dumps(envelope | {"v": 2}), "x")


def test_retention_uses_only_published_pairs(tmp_path):
    archive = Journal(tmp_path, b"x" * 32)
    now = datetime(2026, 12, 27, tzinfo=UTC)
    for i in range(35):
        key = uuid4()
        path = tmp_path / f"{key}.manifest"
        path.write_bytes(
            archive.seal(
                {
                    "format": 1,
                    "backup_id": key,
                    "db_snapshot_at": now - timedelta(days=i),
                    "restic_snapshot_id": f"{i:064x}",
                },
                path.name,
            )
        )
    plan = retention_plan(archive)
    assert len(plan["keep"]) == 16
    assert len(plan["expired"]) == 19
    assert len(list(tmp_path.glob("*.manifest"))) == 35


def test_repair_never_reprocesses_missing_original(tmp_path):
    factory = MagicMock()
    u = factory.begin_service.return_value.__enter__.return_value
    doc = uuid4()
    u.recovery.storage_refs.return_value = [
        StorageRef(doc, None, "original", "ws/x", 3, "0" * 64, 1),
        StorageRef(doc, uuid4(), "extracted_text", "ws/y", 3, "0" * 64, 1),
    ]
    assert verify(factory, tmp_path, repair=True)["errors"] == [
        "original_missing",
        "extracted_text_missing",
    ]
    u.documents.request_reprocess.assert_not_called()
    u.recovery.mark_original_missing.assert_called_once_with(
        u.recovery.storage_refs.return_value[0]
    )
    u.commit.assert_called_once()


def test_export_failure_does_not_ack_pending(tmp_path, monkeypatch):
    factory = MagicMock()
    u = factory.begin_service.return_value.__enter__.return_value
    u.recovery.list_unexported.return_value = (deletion(),)
    archive = Journal(tmp_path, b"x" * 32)
    monkeypatch.setattr(archive, "append", MagicMock(side_effect=OSError))
    with pytest.raises(OSError):
        archive.drain(factory)
    u.recovery.mark_exported.assert_not_called()
    u.commit.assert_not_called()


def test_restic_failure_preserves_last_good_pair(tmp_path, monkeypatch):
    factory = MagicMock()
    rec = factory.begin_service.return_value.__enter__.return_value.recovery
    archive = Journal(tmp_path, b"x" * 32)
    previous = tmp_path / "previous.manifest"
    previous.write_bytes(b"untouched")

    def fail_restic(tool, *args, **kwargs):
        if tool == "pg_dump":
            args[-1].write_bytes(b"synthetic dump")
            return ""
        assert tool == "restic"
        raise RuntimeError("restic failed")

    monkeypatch.setattr("app.admin.recovery.command", fail_restic)
    monkeypatch.setattr("app.admin.recovery.revision", lambda _: "test")
    with pytest.raises(RuntimeError, match="restic failed"):
        backup(factory, "postgresql://localhost/test", tmp_path, archive, "test")
    rec.release.assert_called_once()
    assert list(tmp_path.glob("*.manifest")) == [previous]
    assert previous.read_bytes() == b"untouched"

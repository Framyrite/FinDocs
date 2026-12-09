"""Cross-platform storage and isolated-worker regression tests."""

import errno
from threading import Event
from uuid import uuid4

import pytest

from app.domain.blobs import BlobKey
from app.domain.exceptions import StorageUnavailable
from app.repositories.blobs import LocalBlobStorage
from app.worker import parse_txt


def test_blob_write_and_worker_parse(tmp_path):
    storage = LocalBlobStorage(tmp_path / "blobs")
    key = BlobKey(uuid4(), uuid4(), "original")
    assert storage.is_available()
    payload = "Текст с переносом.\nВторая строка.\n".encode()
    with storage.open_writer(key, 1024) as writer:
        writer.write(payload)
        writer.finish()
    with storage.open(key) as data:
        content = data.read()
    assert content == payload
    result = parse_txt(content, key.document_id, Event())
    assert result.document_id == key.document_id
    assert result.extracted_text == content.decode()


def test_windows_directory_sync_does_not_disable_file_sync(tmp_path, monkeypatch):
    from app.repositories import blobs

    storage = LocalBlobStorage(tmp_path)
    key = BlobKey(uuid4(), uuid4(), "original")
    syncs = []
    real_fsync = blobs.os.fsync

    def record_sync(fd):
        syncs.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(blobs.sys, "platform", "win32")
    monkeypatch.setattr(blobs.os, "fsync", record_sync)
    with storage.open_writer(key, 32) as writer:
        writer.write(b"data")
        writer.finish()
    assert len(syncs) == 1
    with storage.open(key) as data:
        assert data.read() == b"data"


def test_readiness_checks_real_write_and_hides_path(tmp_path, monkeypatch, caplog):
    storage = LocalBlobStorage(tmp_path / "private-data")

    def denied(_directory):
        raise PermissionError(errno.EACCES, "secret contents", str(tmp_path))

    monkeypatch.setattr(storage, "_fsync_dir", denied)
    assert not storage.is_available()
    assert not list((storage._root / "_tmp").iterdir())
    assert not list((storage._root / "ws").glob("**/original"))
    assert "PermissionError" in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "secret contents" not in caplog.text


def test_unix_directory_sync_failure_is_not_ignored(tmp_path, monkeypatch, caplog):
    storage = LocalBlobStorage(tmp_path)
    key = BlobKey(uuid4(), uuid4(), "original")

    def denied(_directory):
        raise PermissionError(errno.EACCES, "secret contents", str(tmp_path))

    monkeypatch.setattr(storage, "_fsync_dir", denied)
    with pytest.raises(StorageUnavailable), storage.open_writer(key, 32) as writer:
        writer.write(b"data")
        writer.finish()
    assert "PermissionError" in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "secret contents" not in caplog.text


def test_readiness_fails_when_tmp_directory_is_not_writable(tmp_path, monkeypatch):
    from app.repositories import blobs

    storage = LocalBlobStorage(tmp_path)
    assert storage.is_available()
    original_open = blobs.os.open

    def fail_tmp(path, *args, **kwargs):
        if getattr(path, "parent", None) == storage._root / "_tmp":
            raise PermissionError(errno.EACCES, "denied")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(blobs.os, "open", fail_tmp)
    assert not storage.is_available()

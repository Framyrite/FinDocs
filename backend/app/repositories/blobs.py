from __future__ import annotations

import contextlib
import errno
import hashlib
import io
import logging
import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.blobs import BlobInfo, BlobKey
from app.domain.exceptions import BlobTooLarge, InsufficientStorage, NotFound, StorageUnavailable
from app.repositories.errors import translate_db_error

_DIR_MODE = 0o700
_FILE_MODE = 0o600
logger = logging.getLogger(__name__)


def _disk_full(reason: str) -> InsufficientStorage:
    logger.warning("Недостаточно места в файловом хранилище: %s", reason)
    return InsufficientStorage("insufficient_storage", "На сервере недостаточно свободного места.")


def _write_error(exc: OSError, code: str) -> StorageUnavailable:
    if exc.errno == errno.ENOSPC:
        return _disk_full("ENOSPC")
    logger.error(
        "Storage operation failed: code=%s type=%s errno=%s", code, type(exc).__name__, exc.errno
    )
    return StorageUnavailable(code, str(exc))


class _RangeFile(io.RawIOBase):
    """Ограниченный поток чтения байтового диапазона [start, end)."""

    def __init__(self, f: BinaryIO, start: int, end: int) -> None:
        self._f = f
        self._f.seek(start)
        self._remaining = max(0, end - start)

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        self._checkClosed()
        if self._remaining <= 0:
            return b""
        to_read = self._remaining if size < 0 else min(size, self._remaining)
        data = self._f.read(to_read)
        self._remaining -= len(data)
        return data

    def close(self) -> None:
        try:
            self._f.close()
        finally:
            super().close()


class LocalBlobWriter:
    def __init__(self, storage: LocalBlobStorage, key: BlobKey, max_bytes: int) -> None:
        self._storage = storage
        self._key = key
        self._max_bytes = max_bytes
        self._target = storage._resolve_safe_path(key)
        self._tmp_dir = storage._root / "_tmp"
        self._tmp_path = self._tmp_dir / f"{uuid4().hex}.part"
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        try:
            self._tmp_dir.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
            self._fd: int | None = os.open(self._tmp_path, flags, _FILE_MODE)
        except OSError as exc:
            raise _write_error(exc, "blob_open_failed") from exc
        self._hasher = hashlib.sha256()
        self._size = 0
        self._finished = False
        self._aborted = False

    def __enter__(self) -> LocalBlobWriter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if not self._finished and not self._aborted:
            self.abort()

    def write(self, data: bytes) -> None:
        if self._finished or self._aborted or self._fd is None:
            raise RuntimeError("BlobWriter is already closed")
        if not data:
            return
        new_size = self._size + len(data)
        if new_size > self._max_bytes:
            self.abort()
            raise BlobTooLarge("payload_too_large", "Превышен максимальный размер файла.")
        view = memoryview(data)
        try:
            while view:
                written = os.write(self._fd, view)
                view = view[written:]
        except OSError as exc:
            self.abort()
            raise _write_error(exc, "blob_write_failed") from exc
        self._hasher.update(data)
        self._size = new_size

    def finish(self) -> BlobInfo:
        if self._finished or self._aborted or self._fd is None:
            raise RuntimeError("BlobWriter cannot be finished twice")
        try:
            os.fsync(self._fd)
            os.close(self._fd)
            self._fd = None
            self._storage._ensure_parent_dirs(self._target)
            os.replace(self._tmp_path, self._target)
            os.chmod(self._target, _FILE_MODE)
            self._storage._fsync_dir(self._target.parent)
            self._finished = True
            return BlobInfo(key=self._key, size_bytes=self._size, sha256=self._hasher.digest())
        except OSError as exc:
            self.abort()
            raise _write_error(exc, "blob_write_failed") from exc

    def abort(self) -> None:
        if self._aborted or self._finished:
            return
        self._aborted = True
        if self._fd is not None:
            with contextlib.suppress(OSError):
                os.close(self._fd)
            self._fd = None
        with contextlib.suppress(OSError):
            self._tmp_path.unlink(missing_ok=True)


class LocalBlobStorage:
    """Локальное файловое хранилище с защитой от symlink-атак и атомарным rename."""

    def __init__(self, root_dir: Path | str, *, min_free_bytes: int = 0) -> None:
        root = Path(root_dir)
        root.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
        self._root = root.resolve(strict=True)
        self._min_free_bytes = min_free_bytes

    def is_available(self) -> bool:
        # Exercise the actual _tmp -> document path, using a disposable random key.
        target = None
        try:
            key = BlobKey(uuid4(), uuid4(), "original")
            target = self._resolve_safe_path(key)
            with self.open_writer(key, 2) as probe:
                probe.write(b"ok")
                probe.finish()
            return True
        except (OSError, StorageUnavailable) as exc:
            cause = exc.__cause__ or exc
            logger.warning(
                "Storage readiness failed: type=%s errno=%s",
                type(cause).__name__,
                getattr(cause, "errno", None),
            )
            return False
        finally:
            if target is not None:
                with contextlib.suppress(OSError):
                    target.unlink(missing_ok=True)
                # Only remove directories inside this probe's private workspace UUID.
                directory = target.parent
                for _ in range(3):
                    with contextlib.suppress(OSError):
                        directory.rmdir()
                    directory = directory.parent

    def _ensure_no_symlink_components(self, path: Path) -> None:
        rel = path.relative_to(self._root)
        cur = self._root
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                raise StorageUnavailable("blob_symlink_forbidden", f"Обнаружен symlink: {cur}")

    def _resolve_safe_path(self, key: BlobKey) -> Path:
        rel = Path(key.path())
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"Unsafe blob path: {rel}")
        candidate = self._root / rel
        resolved_parent = candidate.parent.resolve(strict=False)
        if resolved_parent != self._root and self._root not in resolved_parent.parents:
            raise StorageUnavailable("blob_escape_forbidden", "Выход за пределы FINDOCS_BLOB_DIR.")
        self._ensure_no_symlink_components(candidate)
        return candidate

    def _ensure_parent_dirs(self, target: Path) -> None:
        rel = target.parent.relative_to(self._root)
        cur = self._root
        for part in rel.parts:
            cur = cur / part
            cur.mkdir(mode=_DIR_MODE, exist_ok=True)
            if cur.is_symlink():
                raise StorageUnavailable("blob_symlink_forbidden", f"Обнаружен symlink: {cur}")

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        # Windows cannot open a directory with the POSIX interface. File data is
        # still fsynced before os.replace; directory fsync remains mandatory on Unix.
        if sys.platform == "win32":
            return
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def open_writer(self, key: BlobKey, max_bytes: int) -> LocalBlobWriter:
        if self._min_free_bytes:
            try:
                free_bytes = shutil.disk_usage(self._root).free
            except OSError as exc:
                raise _write_error(exc, "blob_disk_usage_failed") from exc
            if free_bytes < self._min_free_bytes:
                raise _disk_full(f"свободно {free_bytes} байт, порог {self._min_free_bytes}")
        return LocalBlobWriter(self, key, max_bytes)

    def open(self, key: BlobKey) -> BinaryIO:
        target = self._resolve_safe_path(key)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(target, flags)
        except FileNotFoundError as exc:
            raise NotFound("blob_not_found", "Файл не найден в хранилище.") from exc
        except OSError as exc:
            raise StorageUnavailable("blob_read_failed", str(exc)) from exc
        return os.fdopen(fd, "rb")

    def open_range(self, key: BlobKey, start: int, end: int) -> BinaryIO:
        if start < 0 or end < start:
            raise ValueError("Invalid byte range")
        f = self.open(key)
        return _RangeFile(f, start, end)

    def cleanup_temp_files(self, max_age: timedelta = timedelta(hours=24)) -> int:
        tmp_dir = self._root / "_tmp"
        if not tmp_dir.exists():
            return 0
        cutoff = datetime.now(UTC).timestamp() - max_age.total_seconds()
        removed = 0
        for p in tmp_dir.iterdir():
            if p.is_file() and p.stat().st_mtime <= cutoff:
                p.unlink(missing_ok=True)
                removed += 1
        return removed

    def delete(self, key: BlobKey) -> None:
        target = self._resolve_safe_path(key)
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            raise StorageUnavailable("blob_delete_failed", str(exc)) from exc


class PgBlobRecordRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def reserve(self, uow: Any, key: BlobKey, workspace_id: UUID, ttl: timedelta) -> None:
        now = datetime.now(UTC)
        try:
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.blob_objects (
                        storage_key, workspace_id, kind, state, not_before, created_at, updated_at
                    ) VALUES (
                        :storage_key, :ws_id, :kind, 'pending', :not_before, :now, :now
                    )
                    """
                ),
                {
                    "storage_key": key.path(),
                    "ws_id": workspace_id,
                    "kind": key.kind,
                    "not_before": now + ttl,
                    "now": now,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)

    def commit(self, uow: Any, info: BlobInfo) -> None:
        now = datetime.now(UTC)
        try:
            res = self._conn.execute(
                text(
                    """
                    UPDATE findocs.blob_objects
                    SET state = 'committed',
                        size_bytes = :size_bytes,
                        sha256 = :sha256,
                        not_before = NULL,
                        updated_at = :now
                    WHERE storage_key = :storage_key AND state = 'pending'
                    """
                ),
                {
                    "storage_key": info.key.path(),
                    "size_bytes": info.size_bytes,
                    "sha256": info.sha256,
                    "now": now,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        if res.rowcount == 0:
            raise NotFound("blob_record_not_pending", "Зарезервированный blob не найден.")

    def expire_pending(self, key: BlobKey) -> None:
        try:
            self._conn.execute(
                text("""
                    UPDATE findocs.blob_objects
                    SET not_before = now(), updated_at = now()
                    WHERE storage_key = :storage_key AND state = 'pending'
                    """),
                {"storage_key": key.path()},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

    def schedule_delete(self, uow: Any, key: BlobKey, grace: timedelta) -> None:
        now = datetime.now(UTC)
        try:
            self._conn.execute(
                text(
                    """
                    UPDATE findocs.blob_objects
                    SET state = 'deleting',
                        not_before = :not_before,
                        updated_at = :now
                    WHERE storage_key = :storage_key
                    """
                ),
                {
                    "storage_key": key.path(),
                    "not_before": now + grace,
                    "now": now,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)

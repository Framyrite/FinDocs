from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.blobs import BlobKey, BlobStorage
from app.repositories.errors import translate_db_error
from app.repositories.recovery_journal import JournalMixin

_ORIG_RE = re.compile(r"^ws/([0-9a-f-]{36})/doc/([0-9a-f-]{36})/original$")
_EXT_RE = re.compile(
    r"^ws/([0-9a-f-]{36})/doc/([0-9a-f-]{36})/runs/([0-9a-f-]{36})/extracted\.txt$"
)


def parse_blob_key(storage_key: str) -> BlobKey:
    m = _ORIG_RE.match(storage_key)
    if m:
        return BlobKey(UUID(m.group(1)), UUID(m.group(2)), "original")
    m = _EXT_RE.match(storage_key)
    if m:
        return BlobKey(
            UUID(m.group(1)), UUID(m.group(2)), "extracted_text", run_id=UUID(m.group(3))
        )
    raise ValueError(f"Invalid storage_key: {storage_key!r}")


class BlobGarbageCollector:
    """Сборщик мусора для просроченных pending и deleting записей в blob_objects."""

    def cleanup_batch(
        self,
        uow_factory: Any,
        blob_storage: BlobStorage,
        *,
        batch_size: int = 100,
        statement_timeout_ms: int | None = None,
    ) -> int:
        deleted = 0
        with uow_factory.begin_service() as uow:
            if statement_timeout_ms is not None:
                uow.conn.execute(
                    text("SELECT set_config('statement_timeout', :timeout, true)"),
                    {"timeout": f"{statement_timeout_ms}ms"},
                )
            uow.conn.execute(text("SELECT pg_advisory_xact_lock_shared(1178870867, 1)"))
            paused = uow.conn.execute(
                text(
                    "SELECT 1 FROM findocs.maintenance_flags "
                    "WHERE name = 'gc_paused' AND until > clock_timestamp()"
                ),
            ).one_or_none()
            if paused is not None:
                return 0

            rows = uow.conn.execute(
                text(
                    """
                    SELECT b.storage_key
                    FROM findocs.blob_objects b
                    WHERE b.state IN ('pending', 'deleting')
                      AND b.not_before <= clock_timestamp()
                      AND NOT EXISTS (
                          SELECT 1 FROM findocs.documents d WHERE d.storage_key = b.storage_key
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM findocs.processing_runs r
                          WHERE r.extracted_text_key = b.storage_key
                      )
                    ORDER BY b.not_before ASC
                    LIMIT :limit
                    FOR UPDATE SKIP LOCKED
                    """
                ),
                {"limit": batch_size},
            ).all()

            for r in rows:
                key = parse_blob_key(r.storage_key)
                blob_storage.delete(key)
                uow.conn.execute(
                    text("DELETE FROM findocs.blob_objects WHERE storage_key = :key"),
                    {"key": r.storage_key},
                )
                deleted += 1

            if hasattr(blob_storage, "cleanup_temp_files"):
                blob_storage.cleanup_temp_files()
            uow.commit()
        return deleted


class PgAuditRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def add(
        self,
        *,
        actor_user_id: UUID | None,
        workspace_id: UUID | None,
        action: str,
        target_type: str | None = None,
        target_id: UUID | None = None,
        outcome: str = "success",
        request_id: str | None = None,
        ip_prefix: str | None = None,
        meta: Mapping[str, Any] = {},
    ) -> None:
        try:
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.audit_events (
                        actor_user_id, workspace_id, action, target_type, target_id,
                        outcome, request_id, ip_prefix, meta
                    ) VALUES (
                        :actor, :ws, :action, :target_type, :target_id,
                        :outcome, :request_id, CAST(:ip_prefix AS inet), CAST(:meta AS jsonb)
                    )
                    """
                ),
                {
                    "actor": actor_user_id,
                    "ws": workspace_id,
                    "action": action,
                    "target_type": target_type,
                    "target_id": target_id,
                    "outcome": outcome,
                    "request_id": request_id,
                    "ip_prefix": ip_prefix,
                    "meta": json.dumps(dict(meta)),
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)


class PgDeletionJournalRepository(JournalMixin):
    """Existing UoW entry point, now sharing the receipt-verified export path."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn
        self.engine = conn.engine

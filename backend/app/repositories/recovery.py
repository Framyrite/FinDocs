"""Recovery operations for the worker UoW only."""

from collections.abc import Iterator

from sqlalchemy import Connection, Engine, text

from app.domain.blobs import BlobKey
from app.domain.exceptions import IntegrityViolation
from app.domain.recovery import StorageRef
from app.repositories.recovery_journal import JournalMixin
from app.repositories.recovery_pause import PauseMixin
from app.repositories.recovery_replay import ReplayMixin


class PgRecovery(PauseMixin, JournalMixin, ReplayMixin):
    def __init__(self, conn: Connection, engine: Engine):
        self.conn = conn
        self.engine = engine

    def storage_refs(self) -> Iterator[StorageRef]:
        # Drive verification from the documents: an inner join would hide a missing blob.
        rows = self.conn.execute(
            text("""
            WITH required AS (
                SELECT d.id, d.workspace_id, NULL::uuid AS run_id, 'original' AS kind,
                       d.storage_key AS key, d.size_bytes, d.sha256
                FROM findocs.documents d WHERE d.deleted_at IS NULL
                UNION ALL
                SELECT d.id, d.workspace_id, d.active_run_id, 'extracted_text',
                       r.extracted_text_key, NULL::bigint, r.extracted_sha256
                FROM findocs.documents d LEFT JOIN findocs.processing_runs r
                  ON (r.workspace_id,r.document_id,r.id)=(d.workspace_id,d.id,d.active_run_id)
                WHERE d.deleted_at IS NULL AND (d.active_run_id IS NOT NULL OR d.status='ready')
            )
            SELECT r.*, b.size_bytes AS actual_size,
                (b.state='committed' AND b.sha256=r.sha256 AND
                 (r.size_bytes IS NULL OR r.size_bytes=b.size_bytes)) AS valid
            FROM required r LEFT JOIN findocs.blob_objects b
              ON (b.workspace_id,b.storage_key,b.kind)=(r.workspace_id,r.key,r.kind)
            ORDER BY r.id,r.run_id NULLS FIRST
        """)
        )
        refs = []
        for r in rows:
            if not r.valid or r.actual_size is None:
                raise IntegrityViolation("missing_or_invalid_blob_reference")
            if BlobKey(r.workspace_id, r.id, r.kind, run_id=r.run_id).path() != r.key:
                raise IntegrityViolation("blob_key_mismatch")
            refs.append(StorageRef(r.id, r.run_id, r.kind, r.key, r.actual_size, r.sha256.hex()))
        return iter(refs)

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
                SELECT d.id, d.workspace_id, d.version, NULL::uuid AS run_id, 'original' AS kind,
                       d.storage_key AS key, d.size_bytes, d.sha256
                FROM findocs.documents d WHERE d.deleted_at IS NULL
                UNION ALL
                SELECT d.id, d.workspace_id, d.version, d.active_run_id, 'extracted_text',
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
            refs.append(
                StorageRef(r.id, r.run_id, r.kind, r.key, r.actual_size, r.sha256.hex(), r.version)
            )
        return iter(refs)

    def mark_original_missing(self, ref: StorageRef) -> bool:
        """Fence stale inventory and revoke processing leases in the caller's transaction."""
        if ref.kind != "original" or ref.run_id is not None:
            raise ValueError("expected original reference")
        params = {
            "id": ref.document_id,
            "version": ref.document_version,
            "key": ref.key,
            "size": ref.size_bytes,
            "sha": bytes.fromhex(ref.sha256),
        }
        doc = self.conn.execute(
            text("""
                SELECT active_run_id, workspace_id FROM findocs.documents
                WHERE id=:id AND deleted_at IS NULL AND version=:version
                  AND storage_key=:key AND size_bytes=:size AND sha256=:sha
                  AND error_code IS DISTINCT FROM 'original_missing'
                FOR UPDATE
            """),
            params,
        ).one_or_none()
        if doc is None:
            return False
        self.conn.execute(
            text("""
                UPDATE findocs.jobs SET status='cancelled', cancel_requested=true,
                    lease_token=NULL, lease_until=NULL, locked_by=NULL,
                    finished_at=now(), updated_at=now()
                WHERE document_id=:id AND workspace_id=:ws
                  AND kind IN ('process_document','embed_backfill')
                  AND status IN ('queued','running')
            """),
            {"id": ref.document_id, "ws": doc.workspace_id},
        )
        self.conn.execute(
            text("""
                UPDATE findocs.documents SET status='error', error_code='original_missing',
                    active_run_id=NULL, reprocess_state=NULL, reprocess_error_code=NULL,
                    version=version+1, updated_at=now()
                WHERE id=:id
            """),
            {"id": ref.document_id},
        )
        if doc.active_run_id is not None:
            self.conn.execute(
                text("""
                    UPDATE findocs.processing_runs SET status='superseded', superseded_at=now()
                    WHERE id=:run
                """),
                {"run": doc.active_run_id},
            )
        return True

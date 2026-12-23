from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.chats import ResolvedScope, RetrievedChunk
from app.domain.common import AccessContext
from app.domain.documents import ProcessingRunResult, PublishOutcome
from app.domain.embeddings import PublishGuard, RegistryChanged
from app.domain.exceptions import IntegrityViolation, LeaseLost, NotFound, VersionConflict
from app.domain.jobs import JobLease
from app.domain.processing import Anchor
from app.repositories.errors import translate_db_error


class PgProcessingRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def _verify_lease(self, lease: JobLease) -> None:
        row = self._conn.execute(
            text(
                """
                SELECT lease_until FROM findocs.jobs
                WHERE id = :jid
                  AND lease_token = :token
                  AND status = 'running'
                FOR UPDATE
                """
            ),
            {"jid": lease.job_id, "token": lease.lease_token},
        ).one_or_none()
        if row is None or row.lease_until <= self._conn.scalar(text("SELECT clock_timestamp()")):
            raise LeaseLost("lease_lost", "Аренда задачи потеряна.")

    def _verify_publication(self, lease: JobLease, doc_id: UUID, ws: UUID) -> None:
        # The job row is already locked. Check the DB clock after any wait.
        if not self._conn.scalar(
            text("""
            SELECT true FROM findocs.jobs WHERE id=:jid AND lease_token=:token
              AND status='running' AND NOT cancel_requested AND lease_until>clock_timestamp()
              AND document_id=:doc AND workspace_id=:ws AND kind='process_document'
        """),
            {"jid": lease.job_id, "token": lease.lease_token, "doc": doc_id, "ws": ws},
        ):
            raise LeaseLost("lease_lost")

    def publish_run(
        self,
        uow: Any,
        lease: JobLease,
        run: ProcessingRunResult,
        *,
        guard: PublishGuard | None = None,
    ) -> PublishOutcome:
        now = datetime.now(UTC)
        doc_id = run.result.document_id
        if lease.document_id is not None and lease.document_id != doc_id:
            raise IntegrityViolation(
                "lease_document_mismatch",
                "document_id в lease не совпадает с ProcessingResult.",
            )

        ext_key_obj = run.extracted_text_blob.key
        if (
            ext_key_obj.kind != "extracted_text"
            or ext_key_obj.document_id != doc_id
            or ext_key_obj.run_id != run.run_id
        ):
            raise IntegrityViolation(
                "blob_key_mismatch",
                "BlobKey extracted_text не соответствует документу или run_id.",
            )

        profiles = uow.embeddings.lock_profiles()
        # Единый порядок блокировок с soft_delete: сначала documents, затем jobs.
        doc_row = self._conn.execute(
            text(
                """
                SELECT id, workspace_id, deleted_at, active_run_id, version
                FROM findocs.documents
                WHERE id = :doc_id
                FOR UPDATE
                """
            ),
            {"doc_id": doc_id},
        ).one_or_none()

        self._verify_lease(lease)
        if (
            doc_row is None
            and self._conn.execute(
                text(
                    "SELECT cancel_requested AND NOT EXISTS "
                    "(SELECT 1 FROM findocs.workspaces WHERE id = :ws) "
                    "FROM findocs.jobs WHERE id = :jid"
                ),
                {"ws": lease.workspace_id, "jid": lease.job_id},
            ).scalar_one()
        ):
            raise LeaseLost("workspace_purged")

        if doc_row is not None:
            if lease.workspace_id is not None and lease.workspace_id != doc_row.workspace_id:
                raise IntegrityViolation(
                    "lease_workspace_mismatch",
                    "workspace_id в lease не совпадает с документом.",
                )
            if ext_key_obj.workspace_id != doc_row.workspace_id:
                raise IntegrityViolation(
                    "blob_key_workspace_mismatch",
                    "workspace_id в BlobKey не совпадает с документом.",
                )

        extracted_key = ext_key_obj.path()

        try:
            if doc_row is None or doc_row.deleted_at is not None:
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.blob_objects
                        SET state = 'deleting', not_before = :nb, updated_at = :now
                        WHERE storage_key = :key
                        """
                    ),
                    {"key": extracted_key, "nb": now + timedelta(hours=24), "now": now},
                )
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.jobs
                        SET status = 'succeeded', lease_token = NULL, lease_until = NULL,
                            locked_by = NULL, finished_at = :now, updated_at = :now
                        WHERE id = :jid
                        """
                    ),
                    {"jid": lease.job_id, "now": now},
                )
                return PublishOutcome.DOCUMENT_GONE

            required = [m for m in (profiles.active, profiles.building) if m is not None]
            if guard is not None:
                if guard.epoch != profiles.epoch:
                    raise RegistryChanged
                if (
                    guard.document_version != doc_row.version
                    or guard.previous_run_id != doc_row.active_run_id
                ):
                    raise VersionConflict(current_version=doc_row.version)
                if not required:
                    raise IntegrityViolation("embedding_registry_empty")
            elif required:
                raise RegistryChanged
            if set(run.embeddings) != {m.model_id for m in required} or any(
                len(rows) != len(run.result.chunks) for rows in run.embeddings.values()
            ):
                raise IntegrityViolation("embedding_coverage_incomplete")
            self._verify_publication(lease, doc_id, doc_row.workspace_id)
            run.result.validate()
            ws_id = doc_row.workspace_id

            blob_res = self._conn.execute(
                text(
                    """
                    UPDATE findocs.blob_objects
                    SET state = 'committed',
                        size_bytes = :size,
                        sha256 = :sha256,
                        not_before = NULL,
                        updated_at = :now
                    WHERE storage_key = :key AND state = 'pending'
                    """
                ),
                {
                    "key": extracted_key,
                    "size": run.extracted_text_blob.size_bytes,
                    "sha256": run.extracted_text_blob.sha256,
                    "now": now,
                },
            )
            if blob_res.rowcount != 1:
                raise NotFound(
                    "blob_record_not_pending",
                    "Зарезервированный blob extracted_text не найден в состоянии pending.",
                )

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.processing_runs (
                        id, workspace_id, document_id, job_id, job_attempt, status,
                        parser_name, parser_version, pipeline_version, tokenizer_sha256,
                        chunk_size, chunk_overlap, chunk_count,
                        extracted_text_key, extracted_sha256, stats, created_at
                    ) VALUES (
                        :id, :ws, :doc_id, :jid, :attempt, 'succeeded',
                        :parser_name, :parser_version, :pipeline_version, :tok_sha,
                        :chunk_size, :chunk_overlap, :chunk_count,
                        :ext_key, :ext_sha, CAST(:stats AS jsonb), :now
                    )
                    """
                ),
                {
                    "id": run.run_id,
                    "ws": ws_id,
                    "doc_id": doc_id,
                    "jid": lease.job_id,
                    "attempt": lease.attempt,
                    "parser_name": run.result.parser_name,
                    "parser_version": run.result.parser_version,
                    "pipeline_version": run.result.pipeline_version,
                    "tok_sha": run.result.tokenizer_sha256,
                    "chunk_size": run.result.chunk_size,
                    "chunk_overlap": run.result.chunk_overlap,
                    "chunk_count": len(run.result.chunks),
                    "ext_key": extracted_key,
                    "ext_sha": run.extracted_text_blob.sha256,
                    "stats": json.dumps(dict(run.stats)),
                    "now": now,
                },
            )

            block_ids: dict[int, UUID] = {}
            block_params = []
            for b in run.result.blocks:
                bid = uuid5(run.run_id, f"block:{b.position}")
                block_ids[b.position] = bid
                block_params.append(
                    {
                        "id": bid,
                        "ws": ws_id,
                        "doc_id": doc_id,
                        "run_id": run.run_id,
                        "pos": b.position,
                        "btype": b.block_type,
                        "content": b.content,
                        "start_char": b.start_char,
                        "end_char": b.end_char,
                        "anchor": json.dumps(asdict(b.anchor)),
                    }
                )
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.document_blocks (
                        id, workspace_id, document_id, run_id, position,
                        block_type, content, start_char, end_char, anchor
                    ) VALUES (
                        :id, :ws, :doc_id, :run_id, :pos,
                        :btype, :content, :start_char, :end_char, CAST(:anchor AS jsonb)
                    )
                    """
                ),
                block_params,
            )

            chunk_params = []
            for c in run.result.chunks:
                cid = uuid5(run.run_id, f"chunk:{c.position}")
                block_anchor = run.result.blocks[c.block_position].anchor
                chunk_params.append(
                    {
                        "id": cid,
                        "ws": ws_id,
                        "doc_id": doc_id,
                        "run_id": run.run_id,
                        "block_id": block_ids[c.block_position],
                        "pos": c.position,
                        "content": c.content,
                        "start_char": c.start_char,
                        "end_char": c.end_char,
                        "token_count": c.token_count,
                        "anchor": json.dumps(asdict(block_anchor)),
                    }
                )
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.chunks (
                        id, workspace_id, document_id, run_id, block_id, position,
                        content, start_char, end_char, token_count, anchor
                    ) VALUES (
                        :id, :ws, :doc_id, :run_id, :block_id, :pos,
                        :content, :start_char, :end_char, :token_count, CAST(:anchor AS jsonb)
                    )
                    """
                ),
                chunk_params,
            )

            for model in required:
                vectors = run.embeddings[model.model_id]
                uow.embeddings.insert_vectors(
                    model,
                    run.run_id,
                    {c["id"]: v for c, v in zip(chunk_params, vectors, strict=True)},
                )

            warnings_json = json.dumps(
                [{"code": w.code, "pages": list(w.pages)} for w in run.result.warnings]
            )
            self._conn.execute(
                text(
                    """
                    UPDATE findocs.documents
                    SET status = 'ready',
                        error_code = NULL,
                        reprocess_state = NULL,
                        reprocess_error_code = NULL,
                        warnings = CAST(:warnings AS jsonb),
                        page_count = :page_count,
                        active_run_id = :run_id,
                        version = version + 1,
                        updated_at = :now
                    WHERE id = :doc_id
                    """
                ),
                {
                    "warnings": warnings_json,
                    "page_count": run.result.page_count,
                    "run_id": run.run_id,
                    "now": now,
                    "doc_id": doc_id,
                },
            )

            if doc_row.active_run_id is not None:
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.processing_runs
                        SET status = 'superseded', superseded_at = :now
                        WHERE id = :old_run_id
                        """
                    ),
                    {"old_run_id": doc_row.active_run_id, "now": now},
                )

            self._verify_publication(lease, doc_id, ws_id)
            self._conn.execute(
                text(
                    """
                    UPDATE findocs.jobs
                    SET status = 'succeeded', lease_token = NULL, lease_until = NULL,
                        locked_by = NULL, finished_at = :now, updated_at = :now
                    WHERE id = :jid
                    """
                ),
                {"jid": lease.job_id, "now": now},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

        return PublishOutcome.PUBLISHED

    def mark_failed(self, uow: Any, lease: JobLease, error_code: str, retryable: bool) -> None:
        now = datetime.now(UTC)
        try:
            if lease.document_id is not None:
                self._conn.execute(
                    text("SELECT id FROM findocs.documents WHERE id = :doc_id FOR UPDATE"),
                    {"doc_id": lease.document_id},
                )
            self._verify_lease(lease)
            job_row = self._conn.execute(
                text("SELECT cancel_requested FROM findocs.jobs WHERE id = :jid FOR UPDATE"),
                {"jid": lease.job_id},
            ).one()
            if job_row.cancel_requested:
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.jobs
                        SET status = 'cancelled',
                            lease_token = NULL,
                            lease_until = NULL,
                            locked_by = NULL,
                            last_error_code = :err,
                            finished_at = :now,
                            updated_at = :now
                        WHERE id = :jid
                        """
                    ),
                    {"jid": lease.job_id, "err": error_code, "now": now},
                )
                return

            if retryable and lease.attempt < lease.max_attempts:
                delay = timedelta(seconds=30 * (4 ** (lease.attempt - 1)))
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.jobs
                        SET status = 'queued',
                            run_after = :run_after,
                            lease_token = NULL,
                            lease_until = NULL,
                            locked_by = NULL,
                            last_error_code = :err,
                            updated_at = :now
                        WHERE id = :jid
                        """
                    ),
                    {"jid": lease.job_id, "run_after": now + delay, "err": error_code, "now": now},
                )
                return

            self._conn.execute(
                text(
                    """
                    UPDATE findocs.jobs
                    SET status = 'failed',
                        lease_token = NULL,
                        lease_until = NULL,
                        locked_by = NULL,
                        last_error_code = :err,
                        finished_at = :now,
                        updated_at = :now
                    WHERE id = :jid
                    """
                ),
                {"jid": lease.job_id, "err": error_code, "now": now},
            )

            if lease.kind == "process_document" and lease.document_id is not None:
                self._conn.execute(
                    text(
                        """
                        UPDATE findocs.documents
                        SET status = CASE WHEN active_run_id IS NULL THEN 'error' ELSE status END,
                            error_code = CASE
                                WHEN active_run_id IS NULL THEN :err
                                ELSE error_code
                            END,
                            reprocess_state = CASE
                                WHEN active_run_id IS NOT NULL THEN 'failed'
                                ELSE NULL
                            END,
                            reprocess_error_code = CASE
                                WHEN active_run_id IS NOT NULL THEN :err
                                ELSE NULL
                            END,
                            version = version + 1,
                            updated_at = :now
                        WHERE id = :doc_id AND deleted_at IS NULL
                        """
                    ),
                    {"doc_id": lease.document_id, "err": error_code, "now": now},
                )
        except DBAPIError as exc:
            translate_db_error(exc)

    def chunks_for_scope(
        self, ctx: AccessContext, scope: ResolvedScope
    ) -> tuple[RetrievedChunk, ...]:
        run_ids = [d.run_id for d in scope.documents]
        if not run_ids:
            return ()
        try:
            rows = self._conn.execute(
                text(
                    """
                    SELECT id, block_id, document_id, run_id, position,
                           content, start_char, end_char, anchor
                    FROM findocs.chunks
                    WHERE workspace_id = :ws AND run_id = ANY(:run_ids)
                    ORDER BY document_id ASC, position ASC
                    """
                ),
                {"ws": ctx.workspace_id, "run_ids": run_ids},
            ).all()
        except DBAPIError as exc:
            translate_db_error(exc)
        return tuple(
            RetrievedChunk(
                chunk_id=r.id,
                block_id=r.block_id,
                document_id=r.document_id,
                run_id=r.run_id,
                position=r.position,
                content=r.content,
                start_char=r.start_char,
                end_char=r.end_char,
                anchor=Anchor(
                    kind=r.anchor["kind"],
                    page=r.anchor.get("page"),
                    paragraph=r.anchor.get("paragraph"),
                    section=tuple(r.anchor.get("section", ())),
                    table=r.anchor.get("table"),
                    row=r.anchor.get("row"),
                ),
                score=0.0,
                rank=0,
                retriever="lexical",
            )
            for r in rows
        )

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.jobs import JobKind, JobLease
from app.repositories.errors import translate_db_error


def _backoff_for_attempt(attempt: int) -> timedelta:
    # 30s, 2m (120s), 8m (480s) по architecture2.0.md §7.7
    return timedelta(seconds=30 * (4 ** max(0, attempt - 1)))


def _default_max_attempts(kind: JobKind) -> int:
    return 5 if kind in ("purge_document", "purge_workspace") else 3


def _set_statement_timeout(conn: Connection, milliseconds: int | None) -> None:
    if milliseconds is not None:
        conn.execute(
            text("SELECT set_config('statement_timeout', :timeout, true)"),
            {"timeout": f"{milliseconds}ms"},
        )


class PgJobRepository:
    """Очередь задач PostgreSQL с fencing-арендой (claim/heartbeat/reap — own tx)."""

    def __init__(
        self,
        conn: Connection,
        *,
        worker_engine: Engine | None = None,
        lease_ttl: timedelta = timedelta(minutes=10),
    ) -> None:
        self._conn = conn
        self._worker_engine = worker_engine
        self._lease_ttl = lease_ttl

    def enqueue(
        self,
        uow: Any,
        kind: JobKind,
        dedup_key: str,
        *,
        workspace_id: UUID | None,
        document_id: UUID | None,
        payload: Mapping[str, Any] = {},
        max_attempts: int | None = None,
    ) -> UUID:
        now = datetime.now(UTC)
        job_id = uuid4()
        attempts_limit = max_attempts if max_attempts is not None else _default_max_attempts(kind)
        try:
            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.jobs (
                        id, kind, dedup_key, workspace_id, document_id,
                        payload, status, max_attempts, created_at, updated_at
                    ) VALUES (
                        :id, :kind, :dedup_key, :ws, :doc_id,
                        CAST(:payload AS jsonb), 'queued', :max_attempts, :now, :now
                    )
                    """
                ),
                {
                    "id": job_id,
                    "kind": kind,
                    "dedup_key": dedup_key,
                    "ws": workspace_id,
                    "doc_id": document_id,
                    "payload": json.dumps(dict(payload)),
                    "max_attempts": attempts_limit,
                    "now": now,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        return job_id

    def claim(
        self,
        worker_id: str,
        kinds: frozenset[JobKind],
        *,
        statement_timeout_ms: int | None = None,
    ) -> JobLease | None:
        if not kinds:
            return None
        now = datetime.now(UTC)
        lease_token = uuid4()
        lease_until = now + self._lease_ttl

        def _run(conn: Connection) -> JobLease | None:
            _set_statement_timeout(conn, statement_timeout_ms)
            row = conn.execute(
                text(
                    """
                    WITH candidate AS (
                        SELECT id
                        FROM findocs.jobs
                        WHERE status = 'queued'
                          AND cancel_requested = false
                          AND kind = ANY(:kinds)
                          AND run_after <= :now
                        ORDER BY run_after ASC, created_at ASC
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    UPDATE findocs.jobs j
                    SET status = 'running',
                        attempts = j.attempts + 1,
                        lease_token = :token,
                        lease_until = :lease_until,
                        locked_by = :worker_id,
                        updated_at = :now
                    FROM candidate
                    WHERE j.id = candidate.id
                    RETURNING j.id, j.kind, j.lease_token, j.attempts, j.max_attempts,
                              j.lease_until, j.workspace_id, j.document_id, j.payload
                    """
                ),
                {
                    "kinds": list(kinds),
                    "now": now,
                    "token": lease_token,
                    "lease_until": lease_until,
                    "worker_id": worker_id,
                },
            ).one_or_none()
            if row is None:
                return None
            return JobLease(
                job_id=row.id,
                kind=row.kind,
                lease_token=row.lease_token,
                attempt=row.attempts,
                max_attempts=row.max_attempts,
                lease_until=row.lease_until,
                workspace_id=row.workspace_id,
                document_id=row.document_id,
                payload=dict(row.payload or {}),
            )

        if self._worker_engine is not None:
            with self._worker_engine.begin() as conn:
                return _run(conn)
        return _run(self._conn)

    def defer_after_lock(self, lease: JobLease) -> None:
        # The timed-out transaction rolled back. Keep the attempt available for a retry.
        self._conn.execute(
            text("""
                WITH locked AS MATERIALIZED (
                    SELECT id FROM findocs.jobs
                    WHERE id = :id AND lease_token = :token AND status = 'running'
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE findocs.jobs j
                SET status = CASE WHEN cancel_requested THEN 'cancelled' ELSE 'queued' END,
                    attempts = CASE WHEN cancel_requested THEN attempts ELSE attempts - 1 END,
                    finished_at = CASE WHEN cancel_requested THEN clock_timestamp() END,
                    run_after = clock_timestamp() + interval '30 seconds',
                    lease_token = NULL, lease_until = NULL, locked_by = NULL,
                    updated_at = clock_timestamp()
                FROM locked
                WHERE j.id = locked.id AND j.lease_until > clock_timestamp()
            """),
            {"id": lease.job_id, "token": lease.lease_token},
        )

    def is_active(self, lease: JobLease) -> bool:
        return self._conn.execute(
            text("""
                SELECT EXISTS (
                    SELECT 1 FROM findocs.jobs
                    WHERE id = :jid AND lease_token = :token
                      AND status = 'running' AND lease_until > clock_timestamp()
                      AND NOT cancel_requested
                )
            """),
            {"jid": lease.job_id, "token": lease.lease_token},
        ).scalar_one()

    def heartbeat(self, lease: JobLease, *, statement_timeout_ms: int | None = None) -> bool:
        def _run(conn: Connection) -> bool:
            _set_statement_timeout(conn, statement_timeout_ms)
            res = conn.execute(
                text(
                    """
                    WITH locked AS MATERIALIZED (
                        SELECT id FROM findocs.jobs
                        WHERE id = :jid AND lease_token = :token
                          AND status = 'running' AND NOT cancel_requested
                        FOR UPDATE
                    )
                    UPDATE findocs.jobs j
                    SET lease_until = clock_timestamp() + :lease_ttl,
                        updated_at = clock_timestamp()
                    FROM locked
                    WHERE j.id = locked.id AND j.lease_until > clock_timestamp()
                    """
                ),
                {
                    "jid": lease.job_id,
                    "token": lease.lease_token,
                    "lease_ttl": self._lease_ttl,
                },
            )
            return res.rowcount > 0

        if self._worker_engine is not None:
            with self._worker_engine.begin() as conn:
                return _run(conn)
        return _run(self._conn)

    def reap_expired(self, limit: int = 100, *, statement_timeout_ms: int | None = None) -> int:
        count, _ = self.reap_expired_page(limit, statement_timeout_ms=statement_timeout_ms)
        return count

    def reap_expired_page(
        self,
        limit: int = 100,
        *,
        after: tuple[datetime, UUID] | None = None,
        statement_timeout_ms: int | None = None,
    ) -> tuple[int, tuple[datetime, UUID] | None]:
        if limit <= 0:
            return 0, None
        now = datetime.now(UTC)
        scan_limit = limit + 100
        cursor_time, cursor_id = after or (None, None)

        def _run(conn: Connection) -> tuple[int, tuple[datetime, UUID] | None]:
            _set_statement_timeout(conn, statement_timeout_ms)
            candidates = conn.execute(
                text(
                    """
                    SELECT id, document_id, lease_until
                    FROM findocs.jobs
                    WHERE status = 'running' AND lease_until <= :now
                      AND (CAST(:cursor_time AS timestamptz) IS NULL
                           OR (lease_until, id) > (:cursor_time, :cursor_id))
                    ORDER BY lease_until, id
                    LIMIT :scan_limit
                    """
                ),
                {
                    "now": now,
                    "scan_limit": scan_limit,
                    "cursor_time": cursor_time,
                    "cursor_id": cursor_id,
                },
            ).all()

            count = 0
            cursor = None
            for cand in candidates:
                if count >= limit:
                    return count, cursor
                cursor = cand.lease_until, cand.id
                if cand.document_id is not None:
                    locked = conn.execute(
                        text(
                            "SELECT id FROM findocs.documents WHERE id = :doc_id "
                            "FOR UPDATE SKIP LOCKED"
                        ),
                        {"doc_id": cand.document_id},
                    ).one_or_none()
                    if (
                        locked is None
                        and conn.execute(
                            text("SELECT 1 FROM findocs.documents WHERE id = :doc_id"),
                            {"doc_id": cand.document_id},
                        ).first()
                        is not None
                    ):
                        # A busy document must not block other jobs. A missing document
                        # still allows the orphaned job to be reaped.
                        continue
                r = conn.execute(
                    text(
                        """
                        SELECT id, kind, attempts, max_attempts, document_id, cancel_requested
                        FROM findocs.jobs
                        WHERE id = :jid AND status = 'running' AND lease_until <= :now
                        FOR UPDATE SKIP LOCKED
                        """
                    ),
                    {"jid": cand.id, "now": now},
                ).one_or_none()
                if r is None:
                    continue
                count += 1
                if r.cancel_requested:
                    conn.execute(
                        text(
                            """
                            UPDATE findocs.jobs
                            SET status = 'cancelled',
                                lease_token = NULL,
                                lease_until = NULL,
                                locked_by = NULL,
                                finished_at = :now,
                                updated_at = :now
                            WHERE id = :jid
                            """
                        ),
                        {"jid": r.id, "now": now},
                    )
                elif r.attempts < r.max_attempts:
                    delay = _backoff_for_attempt(r.attempts)
                    conn.execute(
                        text(
                            """
                            UPDATE findocs.jobs
                            SET status = 'queued',
                                run_after = :run_after,
                                lease_token = NULL,
                                lease_until = NULL,
                                locked_by = NULL,
                                last_error_code = 'lease_expired',
                                updated_at = :now
                            WHERE id = :jid
                            """
                        ),
                        {"jid": r.id, "run_after": now + delay, "now": now},
                    )
                else:
                    conn.execute(
                        text(
                            """
                            UPDATE findocs.jobs
                            SET status = 'failed',
                                lease_token = NULL,
                                lease_until = NULL,
                                locked_by = NULL,
                                last_error_code = 'lease_expired',
                                finished_at = :now,
                                updated_at = :now
                            WHERE id = :jid
                            """
                        ),
                        {"jid": r.id, "now": now},
                    )
                    if r.kind == "process_document" and r.document_id is not None:
                        conn.execute(
                            text(
                                """
                                UPDATE findocs.documents
                                SET status = CASE
                                        WHEN active_run_id IS NULL THEN 'error'
                                        ELSE status
                                    END,
                                    error_code = CASE
                                        WHEN active_run_id IS NULL THEN 'processing_failed'
                                        ELSE error_code
                                    END,
                                    reprocess_state = CASE
                                        WHEN active_run_id IS NOT NULL THEN 'failed'
                                        ELSE NULL
                                    END,
                                    reprocess_error_code = CASE
                                        WHEN active_run_id IS NOT NULL THEN 'processing_failed'
                                        ELSE NULL
                                    END,
                                    version = version + 1,
                                    updated_at = :now
                                WHERE id = :doc_id AND deleted_at IS NULL
                                """
                            ),
                            {"doc_id": r.document_id, "now": now},
                        )
            # Rotate back once the end is reached so skipped rows can be retried.
            return count, cursor if len(candidates) == scan_limit else None

        if self._worker_engine is not None:
            with self._worker_engine.begin() as conn:
                return _run(conn)
        return _run(self._conn)

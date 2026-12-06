"""Bounded worker cleanup for expired credentials and processing versions."""

from sqlalchemy import text
from sqlalchemy.engine import Connection


class PgRetentionRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def cleanup_batch(self, *, batch_size: int = 100) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        # Fixed table and column names are selected here, never supplied by a caller.
        for table, key, predicate, order in (
            (
                "auth_sessions",
                "id",
                "LEAST(idle_expires_at, expires_at) < now() - interval '30 days'",
                "LEAST(idle_expires_at, expires_at)",
            ),
            (
                "workspace_invitations",
                "id",
                "expires_at < now() - interval '30 days'",
                "expires_at",
            ),
            ("one_time_tokens", "id", "expires_at < now() - interval '30 days'", "expires_at"),
            ("audit_events", "id", "occurred_at < now() - interval '180 days'", "occurred_at"),
            (
                "auth_throttle",
                "key",
                "window_start < now() - interval '1 day' "
                "AND (locked_until IS NULL OR locked_until < now() - interval '1 day')",
                "window_start",
            ),
        ):
            self._conn.execute(
                text(f"""
                    DELETE FROM findocs.{table} WHERE {key} IN (
                        SELECT {key} FROM findocs.{table}
                        WHERE {predicate}
                        ORDER BY {order}, {key}
                        LIMIT :batch_size FOR UPDATE SKIP LOCKED
                    )
                """),
                {"batch_size": batch_size},
            )

        self._conn.execute(
            text("""
                WITH expired AS (
                    SELECT id FROM findocs.processing_runs
                    WHERE status = 'superseded' AND superseded_at <= now() - interval '30 days'
                    ORDER BY superseded_at, id
                    LIMIT :batch_size FOR UPDATE SKIP LOCKED
                ), removed AS (
                    DELETE FROM findocs.processing_runs r USING expired
                    WHERE r.id = expired.id RETURNING r.extracted_text_key
                )
                UPDATE findocs.blob_objects b
                SET state = 'deleting', not_before = now() + interval '24 hours', updated_at = now()
                FROM removed WHERE b.storage_key = removed.extracted_text_key
            """),
            {"batch_size": batch_size},
        )

"""Point-in-time queue gauges for the monitoring adapter."""

from sqlalchemy import Connection, text

from app.domain.monitoring import QueueStats

# Never export user-controlled error strings as metric labels.
_CODES = [
    "archive_too_large",
    "content_too_large",
    "document_corrupted",
    "docx_macros",
    "empty_document",
    "lease_expired",
    "pdf_encrypted",
    "pdf_no_text_layer",
    "processing_failed",
    "processing_timeout",
    "purge_failed",
    "too_many_pages",
    "txt_encoding",
]


class PgMonitoring:
    def __init__(self, conn: Connection):
        self.conn = conn

    def queue_stats(self) -> QueueStats:
        row = self.conn.execute(
            text("""
                WITH failures AS (
                    SELECT CASE WHEN last_error_code = ANY(:codes)
                                THEN last_error_code ELSE 'unknown' END AS code,
                           count(*) AS total
                    FROM findocs.jobs WHERE status = 'failed' GROUP BY 1
                )
                SELECT count(*) AS depth,
                       COALESCE(EXTRACT(EPOCH FROM statement_timestamp() -
                           min(run_after) FILTER (WHERE run_after <= statement_timestamp())), 0)
                           AS oldest_wait_seconds,
                       (SELECT jsonb_object_agg(code,total) FROM failures) AS failed_by_code
                FROM findocs.jobs WHERE status = 'queued'
            """),
            {"codes": _CODES},
        ).one()
        return QueueStats(row.depth, float(row.oldest_wait_seconds), row.failed_by_code or {})

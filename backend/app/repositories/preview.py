from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.domain.documents import DocumentRecord
from app.domain.exceptions import ConflictError, NotFound
from app.repositories.documents import PgDocumentRepository


@dataclass(frozen=True)
class ResolvedPreview:
    document: DocumentRecord
    run_id: UUID
    status: str


class PgPreviewRepository:
    """Чтение предпросмотра в транзакции с контекстом пользователя."""

    def __init__(self, conn: Connection, documents: PgDocumentRepository) -> None:
        self._conn = conn
        self._documents = documents

    def resolve(self, ctx, document_id: UUID, run_id: UUID | None) -> ResolvedPreview:
        doc = self._documents.get(ctx, document_id)
        if doc.status != "ready":
            raise ConflictError("document_not_ready")
        params = {"ws": ctx.workspace_id, "doc": document_id, "run": run_id or doc.active_run_id}
        status = self._conn.execute(
            text("SELECT findocs.lock_preview_run(:ws, :doc, :run)"), params
        ).scalar_one()
        if status is None:
            raise NotFound("preview_run_expired")
        return ResolvedPreview(doc, params["run"], status)

    def metadata(self, ctx, document_id: UUID, *, run_id: UUID | None = None):
        resolved = self.resolve(ctx, document_id, run_id)
        doc, status = resolved.document, resolved.status
        params = {"ws": doc.workspace_id, "doc": doc.id, "run": resolved.run_id}
        count = self._conn.execute(
            text("""
                SELECT count(*) FROM findocs.document_blocks
                WHERE workspace_id = :ws AND document_id = :doc AND run_id = :run
            """),
            params,
        ).scalar_one()
        headings = self._conn.execute(
            text("""
                SELECT id AS block_id, left(content, 200) AS title, anchor AS location,
                       start_char, end_char
                FROM findocs.document_blocks
                WHERE workspace_id = :ws AND document_id = :doc AND run_id = :run
                  AND block_type = 'heading'
                ORDER BY position LIMIT 500
            """),
            params,
        ).mappings()
        return {
            "document_id": doc.id,
            "format": doc.format,
            "run_id": params["run"],
            "run_status": "active" if status == "succeeded" else status,
            "modes": ["pdf_original", "text"] if doc.format == "pdf" else ["text"],
            "page_count": doc.page_count,
            "block_count": count,
            "outline": [dict(row) for row in headings],
        }

    def blocks(
        self,
        ctx,
        document_id: UUID,
        *,
        run_id: UUID | None = None,
        page: int | None = None,
        around_block: UUID | None = None,
        after: int | None = None,
        limit: int = 50,
    ):
        resolved = self.resolve(ctx, document_id, run_id)
        return self.blocks_resolved(
            resolved, page=page, around_block=around_block, after=after, limit=limit
        )

    def blocks_resolved(
        self,
        resolved: ResolvedPreview,
        *,
        page: int | None = None,
        around_block: UUID | None = None,
        after: int | None = None,
        limit: int = 50,
    ):
        if not 1 <= limit <= 100 or (page is not None and page < 1):
            raise ValueError("Invalid preview page or limit")
        if around_block is not None and (page is not None or after is not None):
            raise ValueError("Block window cannot be combined with a page or cursor")
        doc = resolved.document
        params = {"ws": doc.workspace_id, "doc": doc.id, "run": resolved.run_id}
        if page is not None and doc.format != "pdf":
            raise ValueError("Page filter requires PDF")

        base = "workspace_id = :ws AND document_id = :doc AND run_id = :run"
        if around_block is not None:
            position = self._conn.execute(
                text(f"SELECT position FROM findocs.document_blocks WHERE {base} AND id = :block"),
                {**params, "block": around_block},
            ).scalar_one_or_none()
            if position is None:
                raise NotFound("block_not_found")
            after = max(-1, position - limit // 2 - 1)
        rows = (
            self._conn.execute(
                text(f"""
                SELECT id AS block_id, position, block_type, content AS text, start_char, end_char,
                       anchor AS location
                FROM findocs.document_blocks
                WHERE {base} AND position > :after
                  AND (CAST(:page AS text) IS NULL OR anchor ->> 'page' = CAST(:page AS text))
                ORDER BY position LIMIT :fetch
            """),
                {
                    **params,
                    "after": -1 if after is None else after,
                    "page": page,
                    "fetch": limit + 1,
                },
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows[:limit]], rows[limit - 1].position if len(
            rows
        ) > limit else None

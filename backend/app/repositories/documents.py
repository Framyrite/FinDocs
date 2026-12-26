from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import DBAPIError

from app.domain.common import UNSET, AccessContext, CursorKey, Page, Unset, UserRef
from app.domain.documents import DocumentLimits, DocumentQuery, DocumentRecord, NewDocument
from app.domain.exceptions import ConflictError, NotFound, QuotaExceeded, VersionConflict
from app.domain.processing import DocumentWarning
from app.repositories.errors import translate_db_error


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_document(row: Row[Any]) -> DocumentRecord:
    raw_warnings = row.warnings or []
    warnings = tuple(
        DocumentWarning(code=w["code"], pages=tuple(w.get("pages", ()))) for w in raw_warnings
    )
    deleted = row.uploader_status == "deleted"
    display_name = "Удалённый пользователь" if deleted else row.uploader_name
    return DocumentRecord(
        id=row.id,
        workspace_id=row.workspace_id,
        folder_id=row.folder_id,
        filename=row.filename,
        format=row.format,
        size_bytes=row.size_bytes,
        sha256=bytes(row.sha256),
        storage_key=row.storage_key,
        status=row.status,
        error_code=row.error_code,
        reprocess_state=row.reprocess_state,
        reprocess_error_code=row.reprocess_error_code,
        warnings=warnings,
        page_count=row.page_count,
        active_run_id=row.active_run_id,
        uploaded_by=UserRef(id=row.uploaded_by, display_name=display_name, deleted=deleted),
        created_at=row.created_at,
        updated_at=row.updated_at,
        version=row.version,
    )


_DOC_SELECT = """
    SELECT d.*, u.display_name AS uploader_name, u.status AS uploader_status
    FROM findocs.documents d
    JOIN findocs.users u ON u.id = d.uploaded_by
"""


class PgDocumentRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create(
        self, ctx: AccessContext, doc: NewDocument, limits: DocumentLimits
    ) -> DocumentRecord:
        now = datetime.now(UTC)
        size = doc.blob.size_bytes
        storage_key = doc.blob.key.path()
        try:
            reserved = self._conn.execute(
                text(
                    """
                    UPDATE findocs.workspace_usage
                    SET document_count = document_count + 1,
                        storage_bytes = storage_bytes + :size
                    WHERE workspace_id = :ws
                      AND document_count + 1 <= :max_docs
                      AND storage_bytes + :size <= :max_bytes
                    RETURNING document_count, storage_bytes
                    """
                ),
                {
                    "ws": ctx.workspace_id,
                    "size": size,
                    "max_docs": limits.max_documents,
                    "max_bytes": limits.max_storage_bytes,
                },
            ).one_or_none()
            if reserved is None:
                cur = self._conn.execute(
                    text(
                        "SELECT document_count, storage_bytes FROM findocs.workspace_usage "
                        "WHERE workspace_id = :ws"
                    ),
                    {"ws": ctx.workspace_id},
                ).one()
                if cur.document_count + 1 > limits.max_documents:
                    raise QuotaExceeded(
                        "document_limit_reached",
                        limit=limits.max_documents,
                        used=cur.document_count,
                    )
                raise QuotaExceeded(
                    "storage_quota_exceeded",
                    limit=limits.max_storage_bytes,
                    used=cur.storage_bytes,
                )

            if doc.folder_id is not None:
                folder_ok = self._conn.execute(
                    text("SELECT 1 FROM findocs.folders WHERE id = :fid AND workspace_id = :ws"),
                    {"fid": doc.folder_id, "ws": ctx.workspace_id},
                ).one_or_none()
                if folder_ok is None:
                    raise NotFound("folder_not_found", "Папка не найдена.")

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
                {"key": storage_key, "size": size, "sha256": doc.blob.sha256, "now": now},
            )
            if blob_res.rowcount == 0:
                raise NotFound("blob_record_not_pending", "Файл не зарезервирован.")

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.documents (
                        id, workspace_id, folder_id, uploaded_by, filename, format,
                        size_bytes, sha256, storage_key, status, created_at, updated_at, version
                    ) VALUES (
                        :id, :ws, :folder_id, :uploaded_by, :filename, :format,
                        :size, :sha256, :storage_key, 'uploaded', :now, :now, 1
                    )
                    """
                ),
                {
                    "id": doc.id,
                    "ws": ctx.workspace_id,
                    "folder_id": doc.folder_id,
                    "uploaded_by": doc.uploaded_by,
                    "filename": doc.filename,
                    "format": doc.format,
                    "size": size,
                    "sha256": doc.blob.sha256,
                    "storage_key": storage_key,
                    "now": now,
                },
            )

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.jobs (
                        id, kind, dedup_key, workspace_id, document_id, payload, status,
                        created_at, updated_at
                    ) VALUES (
                        :jid, 'process_document', :dedup, :ws, :doc_id,
                        CAST(:payload AS jsonb), 'queued', :now, :now
                    )
                    """
                ),
                {
                    "jid": uuid4(),
                    "dedup": f"process:{doc.id}",
                    "ws": ctx.workspace_id,
                    "doc_id": doc.id,
                    "payload": json.dumps({"mode": "initial"}),
                    "now": now,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)

        return self.get(ctx, doc.id)

    def get(self, ctx: AccessContext, document_id: UUID) -> DocumentRecord:
        row = self._conn.execute(
            text(
                _DOC_SELECT + " WHERE d.id = :id AND d.workspace_id = :ws AND d.deleted_at IS NULL"
            ),
            {"id": document_id, "ws": ctx.workspace_id},
        ).one_or_none()
        if row is None:
            raise NotFound("document_not_found", "Документ не найден.")
        return _row_to_document(row)

    def list(self, ctx: AccessContext, query: DocumentQuery) -> Page[DocumentRecord]:
        where = ["d.workspace_id = :ws", "d.deleted_at IS NULL"]
        params: dict[str, Any] = {"ws": ctx.workspace_id, "limit": query.limit + 1}

        if query.q:
            where.append("d.filename ILIKE :q ESCAPE '\\'")
            params["q"] = f"%{_escape_like(query.q)}%"
        if query.status:
            where.append("d.status = :status")
            params["status"] = query.status
        if query.format:
            where.append("d.format = :format")
            params["format"] = query.format
        if query.folder == "root":
            where.append("d.folder_id IS NULL")
        elif isinstance(query.folder, UUID):
            where.append("d.folder_id = :folder_id")
            params["folder_id"] = query.folder
        if query.created_from is not None:
            where.append("d.created_at >= :created_from")
            params["created_from"] = query.created_from
        if query.created_to is not None:
            where.append("d.created_at < :created_to")
            params["created_to"] = query.created_to

        base_where = " AND ".join(where)
        total = int(
            self._conn.execute(
                text(f"SELECT count(*) FROM findocs.documents d WHERE {base_where}"),
                params,
            ).scalar_one()
        )

        sort_col = {
            "created_at": "d.created_at",
            "filename": "lower(d.filename)",
            "size_bytes": "d.size_bytes",
        }[query.sort]
        direction = "ASC" if query.order == "asc" else "DESC"
        op = ">" if query.order == "asc" else "<"

        page_where = list(where)
        if query.after is not None:
            page_where.append(f"({sort_col}, d.id) {op} (:after_val, :after_id)")
            params["after_val"] = query.after.sort_value
            params["after_id"] = query.after.id

        sql = (
            _DOC_SELECT
            + f" WHERE {' AND '.join(page_where)} "
            + f"ORDER BY {sort_col} {direction}, d.id {direction} LIMIT :limit"
        )
        rows = self._conn.execute(text(sql), params).all()
        has_more = len(rows) > query.limit
        page_rows = rows[: query.limit]
        items = tuple(_row_to_document(r) for r in page_rows)

        next_key: CursorKey | None = None
        if has_more and items:
            last = items[-1]
            sort_val = (
                last.filename.lower() if query.sort == "filename" else getattr(last, query.sort)
            )
            next_key = CursorKey(sort_value=sort_val, id=last.id)

        return Page(items=items, next_key=next_key, total=total)

    def update(
        self,
        ctx: AccessContext,
        document_id: UUID,
        version: int,
        *,
        filename: str | Unset = UNSET,
        folder_id: UUID | None | Unset = UNSET,
    ) -> DocumentRecord:
        sets = ["updated_at = :now", "version = version + 1"]
        params: dict[str, Any] = {
            "id": document_id,
            "ws": ctx.workspace_id,
            "version": version,
            "now": datetime.now(UTC),
        }
        if not isinstance(filename, Unset):
            sets.append("filename = :filename")
            params["filename"] = filename
        if not isinstance(folder_id, Unset):
            if folder_id is not None:
                folder_ok = self._conn.execute(
                    text("SELECT 1 FROM findocs.folders WHERE id = :fid AND workspace_id = :ws"),
                    {"fid": folder_id, "ws": ctx.workspace_id},
                ).one_or_none()
                if folder_ok is None:
                    raise NotFound("folder_not_found", "Папка не найдена.")
            sets.append("folder_id = :folder_id")
            params["folder_id"] = folder_id

        try:
            row = self._conn.execute(
                text(
                    f"UPDATE findocs.documents SET {', '.join(sets)} "
                    "WHERE id = :id AND workspace_id = :ws AND deleted_at IS NULL "
                    "AND version = :version RETURNING id"
                ),
                params,
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)

        if row is None:
            cur = self._conn.execute(
                text(
                    "SELECT version FROM findocs.documents "
                    "WHERE id = :id AND workspace_id = :ws AND deleted_at IS NULL"
                ),
                {"id": document_id, "ws": ctx.workspace_id},
            ).one_or_none()
            if cur is None:
                raise NotFound("document_not_found", "Документ не найден.")
            raise VersionConflict(current_version=cur.version)
        return self.get(ctx, document_id)

    def request_reprocess(self, uow, ctx: AccessContext, document_id: UUID) -> DocumentRecord:
        params = {"ws": ctx.workspace_id, "id": document_id}
        row = self._conn.execute(
            text("""
                UPDATE findocs.documents
                SET status = CASE WHEN status = 'error' THEN 'uploaded' ELSE status END,
                    error_code = NULL,
                    reprocess_state = CASE WHEN status = 'ready' THEN 'queued' END,
                    reprocess_error_code = NULL, updated_at = now(), version = version + 1
                WHERE workspace_id = :ws AND id = :id AND deleted_at IS NULL
                  AND status IN ('ready', 'error')
                  AND (reprocess_state IS NULL OR reprocess_state = 'failed')
                RETURNING status
            """),
            params,
        ).one_or_none()
        if row is None:
            self.get(ctx, document_id)
            raise ConflictError("document_processing")
        uow.jobs.enqueue(
            uow,
            "process_document",
            f"process:{document_id}",
            workspace_id=ctx.workspace_id,
            document_id=document_id,
            payload={"mode": "reprocess" if row.status == "ready" else "initial"},
        )
        return self.get(ctx, document_id)

    def soft_delete(self, ctx: AccessContext, document_id: UUID) -> None:
        self._soft_delete(ctx.workspace_id, document_id)

    def _soft_delete(self, workspace_id: UUID, document_id: UUID) -> None:
        now = datetime.now(UTC)
        try:
            row = self._conn.execute(
                text(
                    """
                    UPDATE findocs.documents
                    SET deleted_at = :now, folder_id = NULL, updated_at = :now,
                        version = version + 1
                    WHERE id = :id AND workspace_id = :ws AND deleted_at IS NULL
                    RETURNING size_bytes
                    """
                ),
                {"id": document_id, "ws": workspace_id, "now": now},
            ).one_or_none()
            if row is None:
                raise NotFound("document_not_found", "Документ не найден.")

            self._conn.execute(
                text(
                    """
                    UPDATE findocs.jobs
                    SET status = 'cancelled', finished_at = :now, updated_at = :now
                    WHERE document_id = :doc_id AND status = 'queued'
                    """
                ),
                {"doc_id": document_id, "now": now},
            )

            self._conn.execute(
                text(
                    """
                    UPDATE findocs.jobs
                    SET cancel_requested = true, updated_at = :now
                    WHERE document_id = :doc_id AND status = 'running'
                    """
                ),
                {"doc_id": document_id, "now": now},
            )

            self._conn.execute(
                text(
                    """
                    UPDATE findocs.workspace_usage
                    SET document_count = GREATEST(0, document_count - 1),
                        storage_bytes = GREATEST(0, storage_bytes - :size)
                    WHERE workspace_id = :ws
                    """
                ),
                {"ws": workspace_id, "size": row.size_bytes},
            )

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.jobs (
                        id, kind, dedup_key, workspace_id, document_id, status,
                        max_attempts, created_at, updated_at
                    ) VALUES (
                        :jid, 'purge_document', :dedup, :ws, :doc_id, 'queued',
                        5, :now, :now
                    )
                    ON CONFLICT (dedup_key) WHERE status IN ('queued', 'running') DO NOTHING
                    """
                ),
                {
                    "jid": uuid4(),
                    "dedup": f"purge_doc:{document_id}",
                    "ws": workspace_id,
                    "doc_id": document_id,
                    "now": now,
                },
            )

            self._conn.execute(
                text(
                    """
                    INSERT INTO findocs.deletion_journal (
                        entity_type, entity_id, workspace_id, action, occurred_at
                    ) VALUES ('document', :doc_id, :ws, 'soft_deleted', :now)
                    """
                ),
                {"doc_id": document_id, "ws": workspace_id, "now": now},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

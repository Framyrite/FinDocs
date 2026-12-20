from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.domain.chats import (
    DocumentsScope,
    FoldersScope,
    ResolvedScope,
    Scope,
    ScopeDocument,
    ScopeError,
    WorkspaceScope,
)
from app.domain.common import AccessContext


class PgScopeResolver:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def resolve(self, uow: Any, ctx: AccessContext, scope: Scope) -> ResolvedScope:
        now = datetime.now(UTC)

        if isinstance(scope, WorkspaceScope):
            rows = self._conn.execute(
                text(
                    """
                    SELECT id, active_run_id, filename, format,
                           (SELECT id FROM findocs.embedding_models
                            WHERE status = 'active') AS model_id
                    FROM findocs.documents
                    WHERE workspace_id = :ws
                      AND deleted_at IS NULL
                      AND status = 'ready'
                      AND active_run_id IS NOT NULL
                    ORDER BY id ASC
                    """
                ),
                {"ws": ctx.workspace_id},
            ).all()
            if not rows:
                raise ScopeError("no_ready_documents", ids=())
            docs = tuple(
                ScopeDocument(
                    document_id=r.id,
                    run_id=r.active_run_id,
                    filename=r.filename,
                    format=r.format,
                )
                for r in rows
            )
            return ResolvedScope(
                workspace_id=ctx.workspace_id,
                normalized=scope,
                documents=docs,
                embedding_model_id=rows[0].model_id,
                resolved_at=now,
            )

        if isinstance(scope, DocumentsScope):
            if not scope.document_ids:
                raise ScopeError("scope_empty", ids=())
            unique_ids = tuple(sorted(set(scope.document_ids), key=str))
            rows = self._conn.execute(
                text(
                    """
                    SELECT id, status, active_run_id, filename, format,
                           (SELECT id FROM findocs.embedding_models
                            WHERE status = 'active') AS model_id
                    FROM findocs.documents
                    WHERE workspace_id = :ws
                      AND deleted_at IS NULL
                      AND id = ANY(:ids)
                    ORDER BY id ASC
                    """
                ),
                {"ws": ctx.workspace_id, "ids": list(unique_ids)},
            ).all()
            by_id = {r.id: r for r in rows}
            missing = tuple(i for i in scope.document_ids if i not in by_id)
            if missing:
                raise ScopeError("scope_invalid", ids=missing)
            not_ready = tuple(
                i
                for i in scope.document_ids
                if by_id[i].status != "ready" or by_id[i].active_run_id is None
            )
            if not_ready:
                raise ScopeError("document_not_ready", ids=not_ready)
            docs = tuple(
                ScopeDocument(
                    document_id=by_id[i].id,
                    run_id=by_id[i].active_run_id,
                    filename=by_id[i].filename,
                    format=by_id[i].format,
                )
                for i in unique_ids
            )
            return ResolvedScope(
                workspace_id=ctx.workspace_id,
                normalized=DocumentsScope(document_ids=unique_ids),
                documents=docs,
                embedding_model_id=rows[0].model_id,
                resolved_at=now,
            )

        if isinstance(scope, FoldersScope):
            if not scope.folder_ids:
                raise ScopeError("scope_empty", ids=())
            unique_fids = tuple(sorted(set(scope.folder_ids), key=str))
            # Единый SQL-запрос проверяет существование всех папок и возвращает ready-документы.
            rows = self._conn.execute(
                text(
                    """
                    WITH RECURSIVE
                    existing_roots AS (
                        SELECT id FROM findocs.folders
                        WHERE workspace_id = :ws AND id = ANY(:fids)
                    ),
                    tree AS (
                        SELECT id FROM existing_roots
                        UNION ALL
                        SELECT f.id FROM findocs.folders f
                        JOIN tree t ON f.parent_id = t.id
                        WHERE :include_sub AND f.workspace_id = :ws
                    ),
                    ready_docs AS (
                        SELECT d.id, d.active_run_id, d.filename, d.format
                        FROM findocs.documents d
                        WHERE d.workspace_id = :ws
                          AND d.deleted_at IS NULL
                          AND d.status = 'ready'
                          AND d.active_run_id IS NOT NULL
                          AND d.folder_id IN (SELECT id FROM tree)
                    )
                    SELECT result.*, (SELECT id FROM findocs.embedding_models
                            WHERE status = 'active') AS model_id
                    FROM (
                    SELECT 'folder' AS row_kind, id AS item_id,
                           NULL::uuid AS active_run_id, NULL::text AS filename, NULL::text AS format
                    FROM existing_roots
                    UNION ALL
                    SELECT 'doc' AS row_kind, id AS item_id, active_run_id, filename, format
                    FROM ready_docs
                    ) AS result
                    ORDER BY row_kind ASC, item_id ASC
                    """
                ),
                {
                    "ws": ctx.workspace_id,
                    "fids": list(unique_fids),
                    "include_sub": scope.include_subfolders,
                },
            ).all()

            found_folders = {r.item_id for r in rows if r.row_kind == "folder"}
            missing_fids = tuple(f for f in scope.folder_ids if f not in found_folders)
            if missing_fids:
                raise ScopeError("scope_invalid", ids=missing_fids)

            docs = tuple(
                ScopeDocument(
                    document_id=r.item_id,
                    run_id=r.active_run_id,
                    filename=r.filename,
                    format=r.format,
                )
                for r in rows
                if r.row_kind == "doc"
            )
            if not docs:
                raise ScopeError("no_ready_documents", ids=())
            return ResolvedScope(
                workspace_id=ctx.workspace_id,
                normalized=FoldersScope(
                    folder_ids=unique_fids, include_subfolders=scope.include_subfolders
                ),
                documents=docs,
                embedding_model_id=rows[0].model_id,
                resolved_at=now,
            )

        raise ScopeError("scope_invalid", ids=())

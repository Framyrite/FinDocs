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
                    SELECT id, active_run_id, filename, format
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
                embedding_model_id=None,
                resolved_at=now,
            )

        if isinstance(scope, DocumentsScope):
            if not scope.document_ids:
                raise ScopeError("scope_empty", ids=())
            unique_ids = tuple(sorted(set(scope.document_ids), key=str))
            rows = self._conn.execute(
                text(
                    """
                    SELECT id, status, active_run_id, filename, format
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
                embedding_model_id=None,
                resolved_at=now,
            )

        if isinstance(scope, FoldersScope):
            if not scope.folder_ids:
                raise ScopeError("scope_empty", ids=())
            unique_fids = tuple(sorted(set(scope.folder_ids), key=str))
            existing_fids = set(
                self._conn.execute(
                    text(
                        "SELECT id FROM findocs.folders "
                        "WHERE workspace_id = :ws AND id = ANY(:fids)"
                    ),
                    {"ws": ctx.workspace_id, "fids": list(unique_fids)},
                ).scalars()
            )
            missing_fids = tuple(f for f in scope.folder_ids if f not in existing_fids)
            if missing_fids:
                raise ScopeError("scope_invalid", ids=missing_fids)

            if scope.include_subfolders:
                rows = self._conn.execute(
                    text(
                        """
                        WITH RECURSIVE tree AS (
                            SELECT id FROM findocs.folders
                            WHERE workspace_id = :ws AND id = ANY(:fids)
                            UNION ALL
                            SELECT f.id FROM findocs.folders f
                            JOIN tree t ON f.parent_id = t.id
                            WHERE f.workspace_id = :ws
                        )
                        SELECT d.id, d.active_run_id, d.filename, d.format
                        FROM findocs.documents d
                        WHERE d.workspace_id = :ws
                          AND d.deleted_at IS NULL
                          AND d.status = 'ready'
                          AND d.active_run_id IS NOT NULL
                          AND d.folder_id IN (SELECT id FROM tree)
                        ORDER BY d.id ASC
                        """
                    ),
                    {"ws": ctx.workspace_id, "fids": list(unique_fids)},
                ).all()
            else:
                rows = self._conn.execute(
                    text(
                        """
                        SELECT d.id, d.active_run_id, d.filename, d.format
                        FROM findocs.documents d
                        WHERE d.workspace_id = :ws
                          AND d.deleted_at IS NULL
                          AND d.status = 'ready'
                          AND d.active_run_id IS NOT NULL
                          AND d.folder_id = ANY(:fids)
                        ORDER BY d.id ASC
                        """
                    ),
                    {"ws": ctx.workspace_id, "fids": list(unique_fids)},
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
                normalized=FoldersScope(
                    folder_ids=unique_fids, include_subfolders=scope.include_subfolders
                ),
                documents=docs,
                embedding_model_id=None,
                resolved_at=now,
            )

        raise ScopeError("scope_invalid", ids=())

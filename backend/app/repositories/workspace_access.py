"""Queries for Alpha personal workspace membership."""

from uuid import UUID

from sqlalchemy import text

from app.repositories.uow import UnitOfWork


def workspace_rows(uow: UnitOfWork, user: UUID, workspace_id: UUID | None = None):
    return (
        uow.conn.execute(
            text("""
            SELECT w.*, u.document_count, u.storage_bytes
            FROM findocs.workspaces w
            JOIN findocs.workspace_usage u ON u.workspace_id = w.id
            WHERE w.personal_owner_id = :user AND w.kind = 'personal'
              AND w.status = 'active' AND (CAST(:ws AS uuid) IS NULL OR w.id = :ws)
            """),
            {"user": user, "ws": workspace_id},
        )
        .mappings()
        .all()
    )

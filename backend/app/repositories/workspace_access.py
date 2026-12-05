"""Queries for Alpha personal workspace membership."""

from uuid import UUID

from sqlalchemy import text

from app.repositories.uow import UnitOfWork


def workspace_rows(uow: UnitOfWork, user: UUID, workspace_id: UUID | None = None):
    return (
        uow.conn.execute(
            text("""
            SELECT w.*, m.role AS my_role, COALESCE(u.document_count, 0) AS document_count,
                   COALESCE(u.storage_bytes, 0) AS storage_bytes,
                   (SELECT count(*) FROM findocs.workspace_members mm
                    WHERE mm.workspace_id = w.id) AS member_count
            FROM findocs.workspaces w
            JOIN findocs.workspace_members m ON m.workspace_id = w.id AND m.user_id = :user
            LEFT JOIN findocs.workspace_usage u ON u.workspace_id = w.id
            WHERE (CAST(:ws AS uuid) IS NULL OR w.id = :ws)
            ORDER BY w.kind, lower(w.name), w.id
            LIMIT 100
            """),
            {"user": user, "ws": workspace_id},
        )
        .mappings()
        .all()
    )

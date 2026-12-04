from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.repositories.errors import translate_db_error


class PgWorkspaceRepository:
    """Операции с пространствами в транзакции вызывающего UoW."""

    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def create_shared(self, *, workspace_id: UUID, owner_id: UUID, name: str) -> UUID:
        """Создать пространство, счётчики и владельца в одной транзакции.

        Контекст пользователя задаётся UoW; идентификатор создаёт вызывающий сервис.
        Commit и rollback остаются за вызывающим кодом.
        """
        params = {"workspace_id": workspace_id, "owner_id": owner_id, "name": name}
        try:
            # INSERT RETURNING невозможен, пока не создано членство и RLS скрывает строку.
            self._conn.execute(
                text("""
                    INSERT INTO findocs.workspaces (id, name, kind, created_by)
                    VALUES (:workspace_id, :name, 'shared', :owner_id)
                """),
                params,
            )
            self._conn.execute(
                text("INSERT INTO findocs.workspace_usage (workspace_id) VALUES (:workspace_id)"),
                params,
            )
            self._conn.execute(
                text("""
                    INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by)
                    VALUES (:workspace_id, :owner_id, 'owner', :owner_id)
                """),
                params,
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        return workspace_id

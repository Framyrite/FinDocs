from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.exceptions import ConflictError, Forbidden, NotFound, VersionConflict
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

    def transfer_ownership(self, *, workspace_id: UUID, new_owner_id: UUID) -> None:
        """Передать владение существующему участнику через защищённую SQL-функцию."""
        try:
            self._conn.execute(
                text("SELECT findocs.app_transfer_ownership(:workspace_id, :new_owner_id)"),
                {"workspace_id": workspace_id, "new_owner_id": new_owner_id},
            )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "P0002":
                raise NotFound("member_not_found", "Участник не найден.") from exc
            translate_db_error(exc)

    def rename(self, *, workspace_id: UUID, version: int, name: str) -> int:
        """Переименовать активное пространство с проверкой версии в транзакции UoW."""
        try:
            row = self._conn.execute(
                text("""
                    UPDATE findocs.workspaces
                    SET name = :name, version = version + 1, updated_at = now()
                    WHERE id = :id AND version = :version AND status = 'active'
                    RETURNING version
                """),
                {"id": workspace_id, "version": version, "name": name},
            ).one_or_none()
            if row is not None:
                return row.version
            current = self._conn.execute(
                text("SELECT version, status FROM findocs.workspaces WHERE id = :id"),
                {"id": workspace_id},
            ).one_or_none()
            if current is None or current.status == "pending_deletion":
                raise NotFound("workspace_not_found", "Пространство не найдено.")
            if current.status == "archived":
                raise ConflictError("workspace_archived", "Пространство в архиве.")
            if current.version != version:
                raise VersionConflict(current_version=current.version)
            # Объект виден, но RLS не разрешает его менять.
            raise Forbidden("forbidden", "Недостаточно прав для изменения пространства.")
        except DBAPIError as exc:
            translate_db_error(exc)

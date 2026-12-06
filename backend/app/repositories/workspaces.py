from __future__ import annotations

from uuid import UUID, uuid4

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
            self._conn.execute(
                text("SELECT id FROM findocs.users WHERE id = :owner_id FOR UPDATE"), params
            )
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
            self.lock_transfer_users(workspace_id, new_owner_id)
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
            raise Forbidden(
                "forbidden",
                "Недостаточно прав для изменения пространства.",
                details={"required_role": "owner"},
            )
        except DBAPIError as exc:
            translate_db_error(exc)

    def set_archived(self, workspace_id: UUID, version: int, *, archived: bool) -> None:
        params = {
            "id": workspace_id,
            "version": version,
            "previous": "active" if archived else "archived",
            "next": "archived" if archived else "active",
            "archived": archived,
        }
        try:
            row = self._conn.execute(
                text("""
                    UPDATE findocs.workspaces
                    SET status = :next, archived_at = CASE WHEN :archived THEN now() END,
                        updated_at = now(), version = version + 1
                    WHERE id = :id AND version = :version
                      AND kind = 'shared' AND status = :previous
                    RETURNING id
                """),
                params,
            ).one_or_none()
            if row is not None:
                return
            current = self._conn.execute(
                text("""
                    SELECT kind, status, version, findocs.app_is_owner(id) AS is_owner
                    FROM findocs.workspaces WHERE id = :id
                """),
                params,
            ).one_or_none()
        except DBAPIError as exc:
            translate_db_error(exc)
        if current is None or current.status == "pending_deletion":
            raise NotFound("workspace_not_found")
        if not current.is_owner:
            raise Forbidden("forbidden", details={"required_role": "owner"})
        if current.version != version:
            raise VersionConflict(current_version=current.version)
        if current.kind != "shared":
            raise ConflictError("personal_workspace")
        raise ConflictError("workspace_archived" if archived else "workspace_not_archived")

    def members(self, workspace_id: UUID, *, user_id: UUID | None = None):
        return (
            self._conn.execute(
                text("""
                SELECT m.user_id, m.role, m.created_at, u.display_name, u.status, u.email
                FROM findocs.workspace_members m JOIN findocs.users u ON u.id = m.user_id
                JOIN findocs.workspaces w ON w.id = m.workspace_id
                WHERE m.workspace_id = :workspace AND w.status IN ('active', 'archived')
                  AND (CAST(:user AS uuid) IS NULL OR m.user_id = :user)
                ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'editor' THEN 1 ELSE 2 END,
                         lower(u.display_name), u.id
                LIMIT 200
            """),
                {"workspace": workspace_id, "user": user_id},
            )
            .mappings()
            .all()
        )

    def _lock_owner(self, workspace_id: UUID):
        row = self._conn.execute(
            text("""
                SELECT kind, status, version, name, delete_after FROM findocs.workspaces
                WHERE id = :workspace AND findocs.app_is_owner(id) FOR UPDATE
            """),
            {"workspace": workspace_id},
        ).one_or_none()
        if row is None:
            raise NotFound("workspace_not_found")
        if row.kind != "shared":
            raise ConflictError("personal_workspace")
        return row

    def schedule_deletion(self, workspace_id: UUID, version: int, confirm_name: str, *, days: int):
        row = self._lock_owner(workspace_id)
        if row.status == "pending_deletion":
            raise NotFound("workspace_not_found")
        if row.version != version:
            raise VersionConflict(current_version=row.version)
        if row.name != confirm_name:
            raise ConflictError("workspace_name_mismatch")
        params = {
            "workspace": workspace_id,
            "version": version + 1,
            "days": days,
            "job": uuid4(),
        }
        # The restricted SQL function can queue the purge after leaving the active state.
        self._conn.execute(
            text("""
                SELECT findocs.schedule_workspace_purge(:workspace, :version, :days, :job)
            """),
            params,
        )

    def restore(self, workspace_id: UUID, version: int):
        row = self._lock_owner(workspace_id)
        if row.status != "pending_deletion":
            raise ConflictError("workspace_not_pending_deletion")
        if row.version != version:
            raise VersionConflict(current_version=row.version)
        restored = self._conn.execute(
            text("""
                UPDATE findocs.workspaces SET status = 'active', delete_after = NULL,
                    updated_at = now(), version = version + 1
                WHERE id = :workspace AND delete_after > clock_timestamp()
                RETURNING id
            """),
            {"workspace": workspace_id},
        ).scalar_one_or_none()
        if restored is None:
            raise ConflictError("workspace_deletion_expired")
        self._conn.execute(
            text("""
                INSERT INTO findocs.deletion_journal (entity_type, entity_id, workspace_id, action)
                VALUES ('workspace', :workspace, :workspace, 'restored')
            """),
            {"workspace": workspace_id},
        )

    def lock_shared_owner(self, workspace_id: UUID):
        row = self._conn.execute(
            text("""
                SELECT kind, status, version FROM findocs.workspaces
                WHERE id = :workspace AND findocs.app_is_owner(id) FOR UPDATE
            """),
            {"workspace": workspace_id},
        ).one_or_none()
        if row is None:
            raise Forbidden("forbidden", details={"required_role": "owner"})
        if row.status == "pending_deletion":
            raise NotFound("workspace_not_found")
        if row.kind != "shared":
            raise ConflictError("personal_workspace")
        return row

    def _lock_membership_user(self, workspace_id: UUID, user_id: UUID):
        self._conn.execute(
            text("SELECT findocs.lock_membership_user(:workspace, :user)"),
            {"workspace": workspace_id, "user": user_id},
        )

    def lock_transfer_users(self, workspace_id: UUID, new_owner_id: UUID) -> None:
        """Lock both participants in a consistent order before locking the workspace."""
        current_user = self._conn.execute(
            text("SELECT findocs.app_current_user_id()")
        ).scalar_one_or_none()
        if current_user is None:
            return
        for user_id in sorted({current_user, new_owner_id}):
            if user_id == current_user:
                self._conn.execute(
                    text("SELECT id FROM findocs.users WHERE id = :user FOR UPDATE"),
                    {"user": user_id},
                )
            else:
                self._lock_membership_user(workspace_id, user_id)

    def change_member_role(self, workspace_id: UUID, user_id: UUID, role: str):
        self._lock_membership_user(workspace_id, user_id)
        self.lock_shared_owner(workspace_id)
        if role not in ("viewer", "editor"):
            raise ValueError("Invalid member role")
        params = {"workspace": workspace_id, "user": user_id, "role": role}
        updated = self._conn.execute(
            text("""
                UPDATE findocs.workspace_members SET role = :role, updated_at = now()
                WHERE workspace_id = :workspace AND user_id = :user AND role <> 'owner'
                RETURNING user_id
            """),
            params,
        ).scalar_one_or_none()
        if updated is None:
            if self.members(workspace_id, user_id=user_id):
                raise ConflictError("cannot_change_owner_role")
            raise NotFound("member_not_found")
        return self.members(workspace_id, user_id=user_id)[0]

    def remove_member(self, workspace_id: UUID, user_id: UUID, *, leave: bool = False):
        self._lock_membership_user(workspace_id, user_id)
        if not leave:
            self.lock_shared_owner(workspace_id)
        params = {"workspace": workspace_id, "user": user_id}
        removed = self._conn.execute(
            text("""
                DELETE FROM findocs.workspace_members m USING findocs.workspaces w
                WHERE m.workspace_id = :workspace AND m.user_id = :user
                  AND m.role <> 'owner' AND w.id = m.workspace_id
                  AND w.kind = 'shared' AND w.status IN ('active', 'archived')
                RETURNING m.user_id
            """),
            params,
        ).scalar_one_or_none()
        if removed is None:
            if self.members(workspace_id, user_id=user_id):
                raise ConflictError(
                    "ownership_transfer_required" if leave else "cannot_remove_owner"
                )
            raise NotFound("member_not_found")
        self._conn.execute(
            text("""
                INSERT INTO findocs.deletion_journal (entity_type, entity_id, workspace_id, action)
                VALUES ('membership', :user, :workspace, 'removed')
            """),
            params,
        )

    def transfer_versioned(self, workspace_id: UUID, new_owner_id: UUID, version: int):
        self.lock_transfer_users(workspace_id, new_owner_id)
        row = self.lock_shared_owner(workspace_id)
        if row.version != version:
            raise VersionConflict(current_version=row.version)
        self._conn.execute(
            text("""
                UPDATE findocs.workspaces SET version = version + 1, updated_at = now()
                WHERE id = :workspace
            """),
            {"workspace": workspace_id},
        )
        self.transfer_ownership(workspace_id=workspace_id, new_owner_id=new_owner_id)

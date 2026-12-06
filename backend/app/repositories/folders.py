from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from app.domain.common import UNSET, AccessContext, Unset
from app.domain.exceptions import ConflictError, Forbidden, NotFound, VersionConflict
from app.repositories.errors import translate_db_error

_FOLDER_SELECT = """
    SELECT f.*, (SELECT count(*) FROM findocs.documents d
                 WHERE d.workspace_id = f.workspace_id AND d.folder_id = f.id
                   AND d.deleted_at IS NULL) AS document_count
    FROM findocs.folders f WHERE f.workspace_id = :workspace
"""


class PgFolderRepository:
    def __init__(self, conn: Connection) -> None:
        self._conn = conn

    def list(self, workspace: UUID):
        return (
            self._conn.execute(
                text(_FOLDER_SELECT + " ORDER BY f.depth, lower(f.name), f.id LIMIT 1000"),
                {"workspace": workspace},
            )
            .mappings()
            .all()
        )

    def get(self, workspace: UUID, folder: UUID):
        row = (
            self._conn.execute(
                text(_FOLDER_SELECT + " AND f.id = :folder"),
                {"workspace": workspace, "folder": folder},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise NotFound("folder_not_found")
        return row

    def _lock_tree(self, ctx: AccessContext) -> None:
        self._conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"findocs:folders:{ctx.workspace_id}"},
        )
        membership = self._conn.execute(
            text("""
                SELECT w.status, m.role FROM findocs.workspaces w
                JOIN findocs.workspace_members m ON m.workspace_id = w.id
                WHERE w.id = :workspace AND m.user_id = :user
            """),
            {"workspace": ctx.workspace_id, "user": ctx.user_id},
        ).one_or_none()
        if membership is None or membership.status == "pending_deletion":
            raise NotFound("workspace_not_found")
        if membership.role == "viewer":
            raise Forbidden("forbidden", details={"required_role": "editor"})
        if membership.status != "active":
            raise ConflictError("workspace_archived")

    def create(self, ctx: AccessContext, folder: UUID, name: str, parent: UUID | None):
        self._lock_tree(ctx)
        workspace = ctx.workspace_id
        if parent is not None and self.get(workspace, parent)["depth"] >= 3:
            raise ConflictError("folder_depth_exceeded", details={"max_depth": 3})
        count = self._conn.execute(
            text("SELECT count(*) FROM findocs.folders WHERE workspace_id = :workspace"),
            {"workspace": workspace},
        ).scalar_one()
        if count >= 1000:
            raise ConflictError("folder_limit_reached")
        try:
            self._conn.execute(
                text("""
                    INSERT INTO findocs.folders (id, workspace_id, parent_id, name, created_by)
                    VALUES (:folder, :workspace, :parent, :name, :user)
                """),
                {
                    "folder": folder,
                    "workspace": workspace,
                    "parent": parent,
                    "name": name,
                    "user": ctx.user_id,
                },
            )
        except DBAPIError as exc:
            translate_db_error(exc)
        return self.get(workspace, folder)

    def update(
        self,
        ctx: AccessContext,
        folder: UUID,
        version: int,
        *,
        name: str | None = None,
        parent: UUID | None | Unset = UNSET,
    ):
        self._lock_tree(ctx)
        workspace = ctx.workspace_id
        row = self.get(workspace, folder)
        if row["version"] != version:
            raise VersionConflict(current_version=row["version"])
        params = {"workspace": workspace, "folder": folder, "name": name or row["name"]}
        moving = not isinstance(parent, Unset) and parent != row["parent_id"]
        descendants = """
            WITH RECURSIVE tree AS (
                SELECT id, depth FROM findocs.folders
                WHERE workspace_id = :workspace AND parent_id = :folder
                UNION ALL
                SELECT child.id, child.depth FROM findocs.folders child
                JOIN tree ON child.parent_id = tree.id
                WHERE child.workspace_id = :workspace
            )
        """
        try:
            if moving:
                new_depth = 1 if parent is None else self.get(workspace, parent)["depth"] + 1
                tree = self._conn.execute(
                    text(descendants + "SELECT id, depth FROM tree"), params
                ).all()
                if parent == folder or any(child.id == parent for child in tree):
                    raise ConflictError("folder_cycle")
                delta = new_depth - row["depth"]
                if max((child.depth for child in tree), default=row["depth"]) + delta > 3:
                    raise ConflictError("folder_depth_exceeded", details={"max_depth": 3})
                self._conn.execute(
                    text("""
                        UPDATE findocs.folders SET parent_id = :parent, name = :name,
                            version = version + 1, updated_at = now()
                        WHERE workspace_id = :workspace AND id = :folder
                    """),
                    params | {"parent": parent},
                )
                if delta and tree:
                    self._conn.execute(
                        text(
                            descendants
                            + """
                            UPDATE findocs.folders f SET depth = f.depth + :delta,
                                version = f.version + 1, updated_at = now()
                            FROM tree WHERE f.id = tree.id
                        """
                        ),
                        params | {"delta": delta},
                    )
            else:
                self._conn.execute(
                    text("""
                        UPDATE findocs.folders SET name = :name,
                            version = version + 1, updated_at = now()
                        WHERE workspace_id = :workspace AND id = :folder
                    """),
                    params,
                )
        except DBAPIError as exc:
            translate_db_error(exc)
        return self.get(workspace, folder)

    def delete(self, ctx: AccessContext, folder: UUID) -> None:
        self._lock_tree(ctx)
        row = self.get(ctx.workspace_id, folder)
        params = {"workspace": ctx.workspace_id, "folder": folder}
        subfolders = self._conn.execute(
            text("""
                SELECT count(*) FROM findocs.folders
                WHERE workspace_id = :workspace AND parent_id = :folder
            """),
            params,
        ).scalar_one()
        if row["document_count"] or subfolders:
            raise ConflictError(
                "folder_not_empty",
                details={"subfolders": subfolders, "documents": row["document_count"]},
            )
        try:
            with self._conn.begin_nested():
                self._conn.execute(
                    text(
                        "DELETE FROM findocs.folders WHERE workspace_id = :workspace "
                        "AND id = :folder"
                    ),
                    params,
                )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23503":
                counts = self._conn.execute(
                    text("""
                        SELECT (SELECT count(*) FROM findocs.folders
                                WHERE workspace_id = :workspace AND parent_id = :folder),
                               (SELECT count(*) FROM findocs.documents
                                WHERE workspace_id = :workspace AND folder_id = :folder
                                  AND deleted_at IS NULL)
                    """),
                    params,
                ).one()
                raise ConflictError(
                    "folder_not_empty", details={"subfolders": counts[0], "documents": counts[1]}
                ) from exc
            translate_db_error(exc)

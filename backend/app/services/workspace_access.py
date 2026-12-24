"""Access checks for Alpha personal workspaces."""

from uuid import UUID

from sqlalchemy import text

from app.domain.common import AccessContext
from app.repositories.uow import UnitOfWork
from app.repositories.workspace_access import workspace_rows
from app.services.errors import ServiceError


def require_workspace(
    uow: UnitOfWork, user: UUID, workspace_id: UUID, *, action: str | None = None
) -> AccessContext:
    if action in ("document.write", "document.delete", "folder.write"):
        uow.conn.execute(
            text("SELECT findocs.lock_workspace_content_access(:ws)"), {"ws": workspace_id}
        )
    rows = workspace_rows(uow, user, workspace_id)
    if not rows or (rows[0]["status"] == "pending_deletion" and action != "workspace.restore"):
        raise ServiceError("workspace_not_found", "Пространство не найдено.")
    row = rows[0]
    role, status = row["my_role"], row["status"]
    if (
        action in ("document.write", "document.delete", "folder.write", "search.diagnostics")
        and role == "viewer"
    ):
        raise ServiceError("forbidden", "Недостаточно прав.", details={"required_role": "editor"})
    if (
        action
        in (
            "workspace.rename",
            "workspace.archive",
            "workspace.transfer",
            "workspace.delete",
            "workspace.restore",
            "invitation.manage",
            "member.change_role",
            "member.remove",
        )
        and role != "owner"
    ):
        raise ServiceError("forbidden", "Недостаточно прав.", details={"required_role": "owner"})
    if status == "archived" and action in (
        "document.write",
        "document.delete",
        "folder.write",
        "workspace.rename",
        "chat.write",
        "chat.ask",
    ):
        raise ServiceError("workspace_archived", "Пространство в архиве.")
    return AccessContext(user, workspace_id, role, status)

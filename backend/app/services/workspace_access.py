"""Access checks for Alpha personal workspaces."""

from uuid import UUID

from app.domain.common import AccessContext
from app.repositories.uow import UnitOfWork
from app.repositories.workspace_access import workspace_rows
from app.services.errors import ServiceError


def require_workspace(uow: UnitOfWork, user: UUID, workspace_id: UUID) -> AccessContext:
    if not workspace_rows(uow, user, workspace_id):
        raise ServiceError("workspace_not_found", "Пространство не найдено.")
    return AccessContext(user, workspace_id, "owner", "active")

"""Shared serialization and access checks for PostgreSQL-backed Alpha routes."""

from dataclasses import asdict
from uuid import UUID

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from sqlalchemy import text

from app.api.alpha_http import ApiError
from app.api.v1.documents_http import parse_document_upload
from app.auth.alpha import timestamp
from app.domain.common import AccessContext
from app.domain.documents import DocumentRecord
from app.repositories.uow import UnitOfWork

ERROR_MESSAGES = {
    "document_corrupted": "Файл повреждён или не читается.",
    "pdf_encrypted": "PDF защищён паролем. Сними защиту и загрузи файл снова.",
    "pdf_no_text_layer": "В PDF нет текстового слоя. OCR пока не поддерживается.",
    "docx_macros": "Документы с макросами не принимаются.",
    "archive_too_large": "Документ слишком сложный для обработки.",
    "too_many_pages": "В PDF больше 500 страниц.",
    "txt_encoding": "Файл должен быть в кодировке UTF-8.",
    "empty_document": "В документе нет текста.",
    "content_too_large": "В документе слишком много текста.",
    "processing_timeout": "Обработка заняла слишком много времени.",
    "processing_failed": "Не удалось обработать документ. Попробуйте позже.",
}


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


def require_workspace(
    uow: UnitOfWork, user: UUID, workspace_id: UUID, *, action: str | None = None
) -> AccessContext:
    rows = workspace_rows(uow, user, workspace_id)
    if not rows or (rows[0]["status"] == "pending_deletion" and action != "workspace.restore"):
        raise ApiError(404, "workspace_not_found", "Пространство не найдено.")
    row = rows[0]
    role, status = row["my_role"], row["status"]
    if action in ("document.write", "document.delete", "folder.write") and role == "viewer":
        raise ApiError(403, "forbidden", "Недостаточно прав.")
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
        raise ApiError(403, "forbidden", "Недостаточно прав.")
    if status == "archived" and action in (
        "document.write",
        "document.delete",
        "folder.write",
        "workspace.rename",
        "chat.write",
        "chat.ask",
    ):
        raise ApiError(409, "workspace_archived", "Пространство в архиве.")
    return AccessContext(user, workspace_id, role, status)


WORKSPACE_ACTIONS = {
    "getWorkspace": "workspace.read",
    "listInvitations": "invitation.manage",
    "createInvitation": "invitation.manage",
    "revokeInvitation": "invitation.manage",
    "transferOwnership": "workspace.transfer",
    "listMembers": "member.list",
    "changeMemberRole": "member.change_role",
    "removeMember": "member.remove",
    "leaveWorkspace": "member.leave",
    "deleteWorkspace": "workspace.delete",
    "restoreWorkspace": "workspace.restore",
    "updateWorkspace": "workspace.rename",
    "archiveWorkspace": "workspace.archive",
    "unarchiveWorkspace": "workspace.archive",
    "listFolders": "folder.read",
    "createFolder": "folder.write",
    "updateFolder": "folder.write",
    "deleteFolder": "folder.write",
    "listDocuments": "document.read",
    "uploadDocument": "document.write",
    "getDocument": "document.read",
    "reprocessDocument": "document.write",
    "updateDocument": "document.write",
    "deleteDocument": "document.delete",
    "getDocumentPreview": "document.read",
    "listPreviewBlocks": "document.read",
    "downloadOriginal": "document.read",
    "listChats": "chat.own",
    "createChat": "chat.own",
    "getChat": "chat.own",
    "updateChat": "chat.own",
    "deleteChat": "chat.own",
    "listMessages": "chat.own",
    "getSource": "chat.own",
    "askQuestion": "chat.ask",
}


def workspace_route(factory, upload_preflight=None):
    class WorkspaceRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()
            if self.operation_id != "uploadDocument":
                return handler

            async def handle_upload(request: Request):
                if upload_preflight is not None:
                    await upload_preflight(request)
                await parse_document_upload(request)
                return await handler(request)

            return handle_upload

        def __init__(self, path, endpoint, **kwargs):
            operation = kwargs.get("operation_id")
            if "{workspace_id}" in path:
                action = WORKSPACE_ACTIONS.get(operation)
                if action is None:
                    raise ValueError(f"Missing workspace access action for {operation}")

                def check_access(request: Request, workspace_id: UUID):
                    with factory.begin(request.state.session.user_id) as uow:
                        user = request.state.session.user_id
                        if action == "workspace.read":
                            if not workspace_rows(uow, user, workspace_id):
                                raise ApiError(
                                    404, "workspace_not_found", "Пространство не найдено."
                                )
                        else:
                            require_workspace(uow, user, workspace_id, action=action)

                check_access.workspace_action = action
                kwargs["dependencies"] = list(kwargs.get("dependencies") or []) + [
                    Depends(check_access)
                ]
                kwargs["openapi_extra"] = dict(kwargs.get("openapi_extra") or {}) | {
                    "x-rbac-action": action
                }
            super().__init__(path, endpoint, **kwargs)

    return WorkspaceRoute


def document_view(record: DocumentRecord, ctx: AccessContext) -> dict:
    # Older reaper versions persisted the internal lease error on documents.
    error_code = "processing_failed" if record.error_code == "lease_expired" else record.error_code
    return {
        "id": record.id,
        "workspace_id": record.workspace_id,
        "folder_id": record.folder_id,
        "filename": record.filename,
        "format": record.format,
        "status": record.status,
        "error_code": error_code,
        "error_message": ERROR_MESSAGES.get(error_code),
        "operation": {
            "kind": "reprocess",
            "state": record.reprocess_state,
            "error_code": record.reprocess_error_code,
            "error_message": ERROR_MESSAGES.get(record.reprocess_error_code),
        }
        if record.reprocess_state
        else None,
        "warnings": [
            {"code": item.code, "pages": list(item.pages)}
            if item.code == "pages_without_text"
            else {"code": item.code}
            for item in record.warnings
        ],
        "size_bytes": record.size_bytes,
        "page_count": record.page_count,
        "uploaded_by": asdict(record.uploaded_by),
        "can_delete": ctx.workspace_status == "active"
        and (
            ctx.role == "owner" or (ctx.role == "editor" and record.uploaded_by.id == ctx.user_id)
        ),
        "created_at": timestamp(record.created_at),
        "updated_at": timestamp(record.updated_at),
        "version": record.version,
    }

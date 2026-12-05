"""Shared serialization and access checks for PostgreSQL-backed Alpha routes."""

from dataclasses import asdict
from uuid import UUID

from fastapi import Depends, Request
from fastapi.routing import APIRoute

from app.auth.alpha import timestamp
from app.domain.documents import DocumentRecord
from app.services.workspace_access import require_workspace

ERROR_MESSAGES = {
    "document_corrupted": "Файл повреждён или не читается.",
    "txt_encoding": "Файл должен быть в кодировке UTF-8.",
    "empty_document": "В документе нет текста.",
    "content_too_large": "В документе слишком много текста.",
    "processing_timeout": "Обработка заняла слишком много времени.",
    "processing_failed": "Не удалось обработать документ. Попробуйте позже.",
}


WORKSPACE_ACTIONS = {
    "getWorkspace": "workspace.read",
    "listDocuments": "document.read",
    "uploadDocument": "document.write",
    "getDocument": "document.read",
    "deleteDocument": "document.delete",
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
            if self.operation_id != "uploadDocument" or upload_preflight is None:
                return handler

            async def handle_upload(request: Request):
                await upload_preflight(request)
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
                        require_workspace(uow, request.state.session.user_id, workspace_id)

                check_access.workspace_action = action
                # Read handlers check access in the same transaction as the read.
                # Mutations retain the preflight until their service has validated its input.
                if operation not in {
                    "getWorkspace",
                    "listDocuments",
                    "getDocument",
                    "downloadOriginal",
                    "listChats",
                    "getChat",
                    "listMessages",
                    "getSource",
                }:
                    kwargs["dependencies"] = list(kwargs.get("dependencies") or []) + [
                        Depends(check_access)
                    ]
                kwargs["openapi_extra"] = dict(kwargs.get("openapi_extra") or {}) | {
                    "x-rbac-action": action
                }
            super().__init__(path, endpoint, **kwargs)

    return WorkspaceRoute


def document_view(record: DocumentRecord) -> dict:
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
        "operation": None,
        "warnings": [
            {"code": item.code, "pages": list(item.pages)}
            if item.code == "pages_without_text"
            else {"code": item.code}
            for item in record.warnings
        ],
        "size_bytes": record.size_bytes,
        "page_count": record.page_count,
        "uploaded_by": asdict(record.uploaded_by),
        "can_delete": True,
        "created_at": timestamp(record.created_at),
        "updated_at": timestamp(record.updated_at),
        "version": record.version,
    }

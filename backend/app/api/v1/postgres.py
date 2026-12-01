"""Shared serialization and access checks for PostgreSQL-backed Alpha routes."""

from dataclasses import asdict
from uuid import UUID

from sqlalchemy import text

from app.api.alpha_http import ApiError
from app.auth.alpha import timestamp
from app.domain.common import AccessContext
from app.domain.documents import DocumentRecord
from app.repositories.uow import UnitOfWork

ERROR_MESSAGES = {
    "document_corrupted": "Файл повреждён или не читается.",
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


def require_workspace(uow: UnitOfWork, user: UUID, workspace_id: UUID) -> AccessContext:
    if not workspace_rows(uow, user, workspace_id):
        raise ApiError(404, "workspace_not_found", "Пространство не найдено.")
    return AccessContext(user, workspace_id, "owner", "active")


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

"""Alpha workspace and document endpoints backed by A2 repositories."""

import hashlib
import logging
import unicodedata
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic.json_schema import SkipJsonSchema
from starlette.concurrency import run_in_threadpool

from app.api.alpha_http import ApiError
from app.api.v1.auth import TextValue
from app.api.v1.cursors import CursorBinding, decode_cursor, encode_cursor
from app.api.v1.documents_http import MAX_TXT_BYTES, original_range, txt_too_large
from app.api.v1.postgres import document_view, workspace_route
from app.api.v1.responses import Document, DocumentPage, Workspace, WorkspaceList, errors
from app.auth.alpha import now, timestamp
from app.domain.blobs import BlobKey, BlobStorage
from app.domain.common import DocumentStatus
from app.domain.documents import DocumentLimits, DocumentQuery
from app.repositories.uow import UnitOfWorkFactory
from app.repositories.workspace_access import workspace_rows
from app.services.document_upload import persist_upload
from app.services.workspace_access import require_workspace

logger = logging.getLogger(__name__)
BINARY_CONTENT = {
    "application/octet-stream": {
        "schema": {"type": "string", "contentMediaType": "application/octet-stream"}
    }
}


def build_pg_document_routes(
    factory: UnitOfWorkFactory,
    storage: BlobStorage,
    limits: DocumentLimits,
    secret: bytes,
    upload_preflight,
) -> APIRouter:
    router = APIRouter(route_class=workspace_route(factory, upload_preflight))
    path = "/workspaces/{workspace_id}/documents"

    def workspace_view(row):
        return {
            "id": row["id"],
            "name": row["name"],
            "kind": "personal",
            "status": "active",
            "my_role": "owner",
            "member_count": 1,
            "archived_at": None,
            "delete_after": None,
            "created_at": timestamp(row["created_at"]),
            "updated_at": timestamp(row["updated_at"]),
            "version": row["version"],
            "usage": {
                "document_count": row["document_count"],
                "document_limit": limits.max_documents,
                "storage_bytes": row["storage_bytes"],
                "storage_limit_bytes": limits.max_storage_bytes,
            },
        }

    @router.get(
        "/workspaces",
        operation_id="listWorkspaces",
        response_model=WorkspaceList,
        responses=errors(401),
    )
    def list_workspaces(request: Request):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            return {"items": [workspace_view(row) for row in workspace_rows(uow, user)]}

    @router.get(
        "/workspaces/{workspace_id}",
        operation_id="getWorkspace",
        response_model=Workspace,
        responses=errors(401, 404, 422),
    )
    def get_workspace(request: Request, workspace_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            rows = workspace_rows(uow, user, workspace_id)
            if not rows:
                raise ApiError(404, "workspace_not_found", "Пространство не найдено.")
            return workspace_view(rows[0])

    @router.get(
        path,
        operation_id="listDocuments",
        response_model=DocumentPage,
        responses=errors(400, 401, 404, 422),
    )
    def list_documents(
        request: Request,
        workspace_id: UUID,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
        q: Annotated[TextValue | None, Query(min_length=1, max_length=100)] = None,
        status: DocumentStatus | SkipJsonSchema[None] = None,
        format: Literal["txt", "pdf", "docx"] | SkipJsonSchema[None] = None,
        folder_id: UUID | Literal["root"] | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        sort: Literal["created_at", "size_bytes", "filename"] = "created_at",
        order: Literal["asc", "desc"] = "desc",
    ):
        user = request.state.session.user_id
        if folder_id not in (None, "root"):
            raise ApiError(422, "validation_error", "Папки пока недоступны.")
        dates = (created_from, created_to)
        if any(value is not None and value.utcoffset() is None for value in dates):
            raise ApiError(422, "validation_error", "Укажи часовой пояс.")
        filters = hashlib.sha256(repr((q, status, format, folder_id, dates)).encode()).hexdigest()
        binding = CursorBinding("listDocuments", workspace_id, filters, sort, order)
        after = decode_cursor(cursor, binding, secret, now=now()) if cursor is not None else None
        query = DocumentQuery(
            q, status, format, folder_id, created_from, created_to, sort, order, limit, after
        )
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            result = uow.documents.list(ctx, query)
        return {
            "items": [document_view(row) for row in result.items],
            "total": result.total,
            "next_cursor": encode_cursor(result.next_key, binding, secret, now=now())
            if result.next_key
            else None,
        }

    @router.post(
        path,
        operation_id="uploadDocument",
        status_code=202,
        response_model=Document,
        responses=errors(401, 403, 404, 409, 413, 415, 422, 429, 507),
    )
    async def upload(
        request: Request,
        workspace_id: UUID,
        file: Annotated[UploadFile, File()],
        folder_id: Annotated[UUID | None, Form()] = None,
    ):
        if folder_id is not None:
            raise ApiError(422, "validation_error", "Папки пока недоступны.")
        name = unicodedata.normalize("NFC", (file.filename or "").strip())
        if not 1 <= len(name) <= 255 or not name.isprintable() or "/" in name or "\\" in name:
            raise ApiError(422, "validation_error", "Некорректное имя файла.")
        if not name.casefold().endswith(".txt"):
            raise ApiError(415, "unsupported_format", "Загрузи TXT-файл.")
        if file.size is not None and file.size > MAX_TXT_BYTES:
            raise txt_too_large()
        record = await run_in_threadpool(
            persist_upload,
            factory,
            storage,
            limits,
            request.state.session.user_id,
            workspace_id,
            name,
            file.file,
            request.state.request_id,
            MAX_TXT_BYTES,
        )
        return document_view(record)

    @router.get(
        path + "/{document_id}",
        operation_id="getDocument",
        response_model=Document,
        responses=errors(401, 404, 422),
    )
    def get_document(request: Request, workspace_id: UUID, document_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            return document_view(uow.documents.get(ctx, document_id))

    @router.delete(
        path + "/{document_id}",
        operation_id="deleteDocument",
        status_code=204,
        responses=errors(401, 403, 404, 409, 422),
    )
    def delete_document(request: Request, workspace_id: UUID, document_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            row = uow.documents.get(ctx, document_id)
            uow.documents.soft_delete(ctx, document_id)
            uow.audit.add(
                actor_user_id=user,
                workspace_id=workspace_id,
                action="document.deleted",
                target_type="document",
                target_id=document_id,
                request_id=request.state.request_id,
                meta={"format": row.format, "size_bytes": row.size_bytes},
            )
            uow.commit()

    @router.get(
        path + "/{document_id}/original",
        operation_id="downloadOriginal",
        response_class=StreamingResponse,
        responses=errors(401, 404, 416, 422)
        | {
            200: {
                "content": BINARY_CONTENT,
                "headers": {"Content-Disposition": {"schema": {"type": "string"}}},
            },
            206: {"description": "Частичное содержимое", "content": BINARY_CONTENT},
        },
    )
    def download(request: Request, workspace_id: UUID, document_id: UUID):
        user = request.state.session.user_id
        key = BlobKey(workspace_id, document_id, "original")
        blob = None
        try:
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace_id)
                row = uow.documents.get(ctx, document_id)
                size = row.size_bytes
                headers = {"Accept-Ranges": "bytes"}
                requested = request.headers.get("range")
                if requested is None:
                    status = 200
                    blob = storage.open(key)
                else:
                    start, end = original_range(requested, size)
                    status = 206
                    headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
                    size = end - start
                    blob = storage.open_range(key, start, end)
                uow.audit.add(
                    actor_user_id=user,
                    workspace_id=workspace_id,
                    action="document.downloaded",
                    target_type="document",
                    target_id=document_id,
                    request_id=request.state.request_id,
                    meta={"format": row.format, "size_bytes": row.size_bytes},
                )
                uow.commit()
        except Exception:
            if blob is not None:
                blob.close()
            raise

        def contents():
            with blob:
                while data := blob.read(64 * 1024):
                    yield data

        return StreamingResponse(
            contents(),
            status_code=status,
            media_type="application/octet-stream",
            headers=headers
            | {
                "Content-Disposition": "attachment; filename=\"document.txt\"; filename*=UTF-8''"
                + quote(row.filename, safe=""),
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
                "Cache-Control": "private, no-store",
                "Content-Length": str(size),
            },
        )

    return router

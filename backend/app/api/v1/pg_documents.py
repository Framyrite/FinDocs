"""Alpha workspace and document endpoints backed by A2 repositories."""

import hashlib
import logging
import unicodedata
from datetime import datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from starlette.concurrency import run_in_threadpool

from app.api.alpha_http import ApiError
from app.api.v1.auth import TextValue
from app.api.v1.cursors import CursorBinding, CursorKey, decode_cursor, encode_cursor
from app.api.v1.documents_http import MAX_TXT_BYTES, original_range, txt_too_large
from app.api.v1.memory_documents import Status
from app.api.v1.postgres import document_view, require_workspace, workspace_route, workspace_rows
from app.api.v1.responses import (
    Document,
    DocumentPage,
    PreviewBlockPage,
    PreviewInfo,
    Workspace,
    WorkspaceList,
    errors,
)
from app.auth.alpha import now, timestamp
from app.domain.blobs import BlobKey, BlobStorage
from app.domain.documents import DocumentLimits, DocumentQuery, NewDocument
from app.domain.exceptions import BlobTooLarge, QuotaExceeded
from app.repositories.uow import UnitOfWorkFactory

logger = logging.getLogger(__name__)
BINARY_CONTENT = {
    "application/octet-stream": {
        "schema": {"type": "string", "contentMediaType": "application/octet-stream"}
    }
}


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[TextValue, Field(min_length=1, max_length=100)]


class WorkspaceVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Annotated[int, Field(ge=1)]


class WorkspacePatch(WorkspaceCreate, WorkspaceVersion):
    pass


def workspace_name(value: str) -> str:
    name = unicodedata.normalize("NFC", value.strip())
    if not name or len(name) > 100:
        raise ApiError(422, "validation_error", "Укажи название пространства.")
    return name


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
            "kind": row["kind"],
            "status": row["status"],
            "my_role": row["my_role"],
            "member_count": row["member_count"],
            "archived_at": timestamp(row["archived_at"]) if row["archived_at"] else None,
            "delete_after": timestamp(row["delete_after"]) if row["delete_after"] else None,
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

    @router.post(
        "/workspaces",
        operation_id="createWorkspace",
        status_code=201,
        response_model=Workspace,
        responses=errors(401, 403, 409, 422),
    )
    def create_workspace(request: Request, body: WorkspaceCreate):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            workspace_id = uow.workspaces.create_shared(
                workspace_id=uuid4(), owner_id=user, name=workspace_name(body.name)
            )
            result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
            uow.commit()
            return result

    @router.patch(
        "/workspaces/{workspace_id}",
        operation_id="updateWorkspace",
        response_model=Workspace,
        responses=errors(401, 403, 404, 409, 422),
    )
    def update_workspace(request: Request, workspace_id: UUID, body: WorkspacePatch):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id, action="workspace.rename")
            uow.workspaces.rename(
                workspace_id=workspace_id, version=body.version, name=workspace_name(body.name)
            )
            result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
            uow.commit()
            return result

    def change_archive(request: Request, workspace_id: UUID, version: int, archived: bool):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id, action="workspace.archive")
            uow.workspaces.set_archived(workspace_id, version, archived=archived)
            result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
            uow.commit()
            return result

    @router.post(
        "/workspaces/{workspace_id}/archive",
        operation_id="archiveWorkspace",
        response_model=Workspace,
        responses=errors(401, 403, 404, 409),
    )
    def archive_workspace(request: Request, workspace_id: UUID, body: WorkspaceVersion):
        return change_archive(request, workspace_id, body.version, True)

    @router.post(
        "/workspaces/{workspace_id}/unarchive",
        operation_id="unarchiveWorkspace",
        response_model=Workspace,
        responses=errors(401, 403, 404, 409),
    )
    def unarchive_workspace(request: Request, workspace_id: UUID, body: WorkspaceVersion):
        return change_archive(request, workspace_id, body.version, False)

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
        status: Status | SkipJsonSchema[None] = None,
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
            "items": [document_view(row, ctx) for row in result.items],
            "total": result.total,
            "next_cursor": encode_cursor(result.next_key, binding, secret, now=now())
            if result.next_key
            else None,
        }

    def persist_upload(user, workspace, name, file, request_id):
        prefix = file.read(8192)
        if not prefix:
            raise ApiError(422, "empty_file", "Файл пуст.")
        if b"\0" in prefix:
            raise ApiError(422, "validation_error", "TXT-файл содержит двоичные данные.")
        document_id = uuid4()
        key = BlobKey(workspace, document_id, "original")
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace, action="document.write")
            uow.blobs.reserve(uow, key, workspace, timedelta(hours=1))
            uow.commit()
        try:
            with storage.open_writer(key, MAX_TXT_BYTES) as writer:
                writer.write(prefix)
                while chunk := file.read(64 * 1024):
                    writer.write(chunk)
                info = writer.finish()
        except BlobTooLarge as exc:
            raise txt_too_large() from exc
        try:
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace, action="document.write")
                record = uow.documents.create(
                    ctx,
                    NewDocument(document_id, workspace, None, user, name, "txt", info),
                    limits,
                )
                uow.audit.add(
                    actor_user_id=user,
                    workspace_id=workspace,
                    action="document.uploaded",
                    target_type="document",
                    target_id=record.id,
                    request_id=request_id,
                    meta={"format": record.format, "size_bytes": record.size_bytes},
                )
                uow.commit()
        except QuotaExceeded:
            # Finalization rolled back. The unpublished file can be collected on the next sweep.
            try:
                with factory.begin(user) as uow:
                    uow.blobs.expire_pending(key)
                    uow.commit()
            except Exception:
                logger.warning("Could not expedite GC for rejected upload %s", document_id)
            raise
        return document_view(record, ctx)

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
        return await run_in_threadpool(
            persist_upload,
            request.state.session.user_id,
            workspace_id,
            name,
            file.file,
            request.state.request_id,
        )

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
            return document_view(uow.documents.get(ctx, document_id), ctx)

    @router.delete(
        path + "/{document_id}",
        operation_id="deleteDocument",
        status_code=204,
        responses=errors(401, 403, 404, 409, 422),
    )
    def delete_document(request: Request, workspace_id: UUID, document_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="document.delete")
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

    def preview_location(row):
        anchor = row["location"]
        kind = anchor["kind"]
        if kind == "txt":
            return {"kind": kind, "start_char": row["start_char"], "end_char": row["end_char"]}
        table = (
            {"table": anchor["table"], "row": anchor["row"]}
            if anchor.get("table") is not None and anchor.get("row") is not None
            else None
        )
        if kind == "pdf":
            return {"kind": kind, "page": anchor["page"], "table": table}
        return {
            "kind": kind,
            "paragraph": anchor.get("paragraph"),
            "section": anchor.get("section", []),
            "table": table,
        }

    @router.get(
        path + "/{document_id}/preview",
        operation_id="getDocumentPreview",
        response_model=PreviewInfo,
        responses=errors(401, 404, 409),
    )
    def get_preview(
        request: Request, workspace_id: UUID, document_id: UUID, run_id: UUID | None = None
    ):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            result = uow.preview.metadata(ctx, document_id, run_id=run_id)
        result["outline"] = [
            {
                "block_id": row["block_id"],
                "title": row["title"],
                "level": max(1, min(9, len(row["location"].get("section") or []))),
                "location": preview_location(row),
            }
            for row in result["outline"]
        ]
        return result

    @router.get(
        path + "/{document_id}/preview/blocks",
        operation_id="listPreviewBlocks",
        response_model=PreviewBlockPage,
        responses=errors(400, 401, 404, 409),
    )
    def list_preview_blocks(
        request: Request,
        workspace_id: UUID,
        document_id: UUID,
        run_id: UUID | None = None,
        page: int | None = Query(None, ge=1),
        around_block: UUID | None = None,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
    ):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            if run_id is None:
                run_id = uow.documents.get(ctx, document_id).active_run_id
            binding = CursorBinding(
                "listPreviewBlocks",
                workspace_id,
                f"{document_id}/{run_id}/{page}",
                "position",
                "asc",
            )
            after = (
                decode_cursor(cursor, binding, secret, now=now()).sort_value
                if cursor is not None
                else None
            )
            try:
                rows, next_position = uow.preview.blocks(
                    ctx,
                    document_id,
                    run_id=run_id,
                    page=page,
                    around_block=around_block,
                    after=after,
                    limit=limit,
                )
            except ValueError as exc:
                raise ApiError(400, "invalid_preview_query", str(exc)) from exc
        return {
            "run_id": run_id,
            "items": [dict(row, location=preview_location(row)) for row in rows],
            "next_cursor": encode_cursor(
                CursorKey(next_position, rows[-1]["block_id"]), binding, secret, now=now()
            )
            if next_position is not None
            else None,
        }

    return router

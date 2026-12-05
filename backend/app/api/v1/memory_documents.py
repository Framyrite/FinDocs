"""Personal workspace and TXT document services for the disposable Alpha backend."""

import asyncio
import hashlib
import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile

from app.api.alpha_http import ApiError
from app.api.v1.auth import TextValue
from app.api.v1.cursors import CursorBinding, CursorKey, decode_cursor, encode_cursor
from app.api.v1.documents_http import MAX_TXT_BYTES, original_range, txt_too_large
from app.auth.alpha import Account, AuthService, now, timestamp
from app.domain.common import DocumentStatus
from app.processing import (
    ContentTooLargeError,
    EmptyDocumentError,
    InvalidTxtContentError,
    InvalidTxtEncodingError,
    process_txt_v2,
)

Status = DocumentStatus


@dataclass(slots=True)
class Document:
    workspace: UUID
    owner: UUID
    name: str
    original: bytes
    id: UUID = field(default_factory=uuid4)
    created: datetime = field(default_factory=now)
    updated: datetime = field(default_factory=now)
    status: Status = "uploaded"
    version: int = 1
    error: tuple[str, str] | None = None
    run: UUID | None = None
    result: object = None

    def view(self, user: Account) -> dict:
        return {
            "id": self.id,
            "workspace_id": self.workspace,
            "folder_id": None,
            "filename": self.name,
            "format": "txt",
            "status": self.status,
            "error_code": self.error[0] if self.error else None,
            "error_message": self.error[1] if self.error else None,
            "operation": None,
            "warnings": [],
            "size_bytes": len(self.original),
            "page_count": None,
            "uploaded_by": {"id": self.owner, "display_name": user.display_name, "deleted": False},
            "can_delete": True,
            "created_at": timestamp(self.created),
            "updated_at": timestamp(self.updated),
            "version": self.version,
        }

    def transition(self, status: Status) -> None:
        self.status = status
        self.updated = now()
        self.version += 1


class MemoryDocuments:
    def __init__(self, auth: AuthService, *, max_count: int, max_bytes: int, secret: bytes):
        self.auth = auth
        self.max_count = max_count
        self.max_bytes = max_bytes
        self.secret = secret
        self.documents: dict[UUID, Document] = {}
        self.tasks: set[asyncio.Task] = set()
        self.processing = asyncio.Semaphore(1)

    def access(self, user: UUID, workspace: UUID) -> Account:
        account = self.auth.repo.accounts[user]
        if account.workspace != workspace:
            raise ApiError(404, "workspace_not_found", "Пространство не найдено.")
        return account

    def get(self, user: UUID, workspace: UUID, document_id: UUID) -> Document:
        self.access(user, workspace)
        document = self.documents.get(document_id)
        if document is None or document.workspace != workspace:
            raise ApiError(404, "document_not_found", "Документ не найден.")
        return document

    def items(self, workspace: UUID) -> list[Document]:
        return [document for document in self.documents.values() if document.workspace == workspace]

    def workspace(self, account: Account) -> dict:
        items = self.items(account.workspace)
        return {
            "id": account.workspace,
            "name": "Личное пространство",
            "kind": "personal",
            "status": "active",
            "my_role": "owner",
            "member_count": 1,
            "usage": {
                "document_count": len(items),
                "document_limit": self.max_count,
                "storage_bytes": sum(len(row.original) for row in items),
                "storage_limit_bytes": self.max_bytes,
            },
            "created_at": timestamp(account.created),
            "updated_at": timestamp(account.created),
            "archived_at": None,
            "delete_after": None,
            "version": 1,
        }

    def add(self, account: Account, name: str, data: bytes) -> Document:
        items = self.items(account.workspace)
        if len(items) >= self.max_count:
            raise ApiError(409, "document_limit_reached", "Достигнут лимит документов.")
        used = sum(len(item.original) for item in items)
        if used + len(data) > self.max_bytes:
            raise ApiError(
                409,
                "storage_quota_exceeded",
                "Недостаточно места в пространстве.",
                details={"limit": self.max_bytes, "used": used},
            )
        document = Document(account.workspace, account.id, name, data)
        self.documents[document.id] = document
        task = asyncio.create_task(self.process(document))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return document

    async def process(self, document: Document) -> None:
        async with self.processing:
            if document.id not in self.documents:
                return
            document.transition("processing")
            for attempt in range(3):
                try:
                    result = await asyncio.to_thread(process_txt_v2, document.original, document.id)
                except InvalidTxtEncodingError as exc:
                    error = ("txt_encoding", str(exc))
                    break
                except InvalidTxtContentError as exc:
                    error = ("document_corrupted", str(exc))
                    break
                except EmptyDocumentError as exc:
                    error = ("empty_document", str(exc))
                    break
                except ContentTooLargeError as exc:
                    error = ("content_too_large", str(exc))
                    break
                except Exception:
                    error = (
                        "processing_failed",
                        "Не удалось обработать документ. Попробуйте позже.",
                    )
                    if attempt < 2:
                        await asyncio.sleep((30, 120)[attempt])
                        if document.id not in self.documents:
                            return
                else:
                    if document.id in self.documents:
                        document.result, document.run = result, uuid4()
                        document.transition("ready")
                    return
            if document.id in self.documents:
                document.error = error
                document.transition("error")


def page(rows, *, key, limit, cursor, binding, secret, reverse=True):
    current = now()
    rows = sorted(rows, key=lambda row: (key(row), row.id), reverse=reverse)
    if cursor is not None:
        decoded = decode_cursor(cursor, binding, secret, now=current)
        boundary = decoded.sort_value, decoded.id
        rows = [
            row
            for row in rows
            if ((key(row), row.id) < boundary if reverse else (key(row), row.id) > boundary)
        ]
    last = rows[limit - 1] if len(rows) > limit else None
    next_cursor = (
        encode_cursor(CursorKey(key(last), last.id), binding, secret, now=current)
        if last is not None
        else None
    )
    return rows[:limit], next_cursor


def build_document_routes(
    service: MemoryDocuments, *, on_delete: Callable[[UUID], None]
) -> APIRouter:
    router = APIRouter()
    path = "/workspaces/{workspace_id}/documents"

    @router.get("/workspaces", operation_id="listWorkspaces")
    async def workspaces(request: Request):
        return {
            "items": [service.workspace(service.auth.repo.accounts[request.state.session.user_id])]
        }

    @router.get("/workspaces/{workspace_id}", operation_id="getWorkspace")
    async def workspace(request: Request, workspace_id: UUID):
        return service.workspace(service.access(request.state.session.user_id, workspace_id))

    @router.get(path, operation_id="listDocuments")
    async def list_documents(
        request: Request,
        workspace_id: UUID,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
        q: Annotated[TextValue | None, Query(min_length=1, max_length=100)] = None,
        status: Status | None = None,
        format: Literal["txt", "pdf", "docx"] | None = None,
        folder_id: UUID | Literal["root"] | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        sort: Literal["created_at", "size_bytes", "filename"] = "created_at",
        order: Literal["asc", "desc"] = "desc",
    ):
        account = service.access(request.state.session.user_id, workspace_id)
        if folder_id not in (None, "root"):
            raise ApiError(422, "validation_error", "Папки пока недоступны.")
        if any(
            date is not None and date.utcoffset() is None for date in (created_from, created_to)
        ):
            raise ApiError(422, "validation_error", "Укажи часовой пояс.")
        term = q.casefold() if q else ""
        rows = [
            document
            for document in service.items(workspace_id)
            if term in document.name.casefold()
            and status in (None, document.status)
            and format in (None, "txt")
            and (created_from is None or document.created >= created_from)
            and (created_to is None or document.created < created_to)
        ]
        filters = hashlib.sha256(
            json.dumps(
                [term, status, format, folder_id, str(created_from), str(created_to)]
            ).encode()
        ).hexdigest()
        key = {
            "created_at": lambda row: row.created,
            "filename": lambda row: row.name.casefold(),
            "size_bytes": lambda row: len(row.original),
        }[sort]
        items, next_cursor = page(
            rows,
            key=key,
            limit=limit,
            cursor=cursor,
            binding=CursorBinding("listDocuments", workspace_id, filters, sort, order),
            secret=service.secret,
            reverse=order == "desc",
        )
        return {
            "items": [document.view(account) for document in items],
            "total": len(rows),
            "next_cursor": next_cursor,
        }

    @router.post(path, operation_id="uploadDocument", status_code=202)
    async def upload(
        request: Request,
        workspace_id: UUID,
        file: Annotated[UploadFile, File()],
        folder_id: Annotated[UUID | None, Form()] = None,
    ):
        account = service.access(request.state.session.user_id, workspace_id)
        if folder_id is not None:
            raise ApiError(422, "validation_error", "Папки пока недоступны.")
        name = unicodedata.normalize("NFC", (file.filename or "").strip())
        if not 1 <= len(name) <= 255 or not name.isprintable() or "/" in name or "\\" in name:
            raise ApiError(422, "validation_error", "Некорректное имя файла.")
        if not name.casefold().endswith(".txt"):
            raise ApiError(415, "unsupported_format", "Загрузи TXT-файл.")
        data = await file.read(MAX_TXT_BYTES + 1)
        if len(data) > MAX_TXT_BYTES:
            raise txt_too_large()
        if not data:
            raise ApiError(422, "empty_file", "Файл пуст.")
        if b"\0" in data[:8192]:
            raise ApiError(422, "validation_error", "TXT-файл содержит двоичные данные.")
        return service.add(account, name, data).view(account)

    @router.get(path + "/{document_id}", operation_id="getDocument")
    async def get_document(request: Request, workspace_id: UUID, document_id: UUID):
        user = request.state.session.user_id
        return service.get(user, workspace_id, document_id).view(service.auth.repo.accounts[user])

    @router.delete(path + "/{document_id}", operation_id="deleteDocument", status_code=204)
    async def delete_document(request: Request, workspace_id: UUID, document_id: UUID):
        service.get(request.state.session.user_id, workspace_id, document_id)
        del service.documents[document_id]
        on_delete(document_id)

    @router.get(path + "/{document_id}/original", operation_id="downloadOriginal")
    async def download(request: Request, workspace_id: UUID, document_id: UUID):
        document = service.get(request.state.session.user_id, workspace_id, document_id)
        data, status = document.original, 200
        headers = {"Accept-Ranges": "bytes"}
        if (requested := request.headers.get("range")) is not None:
            start, end = original_range(requested, len(data))
            headers["Content-Range"] = f"bytes {start}-{end - 1}/{len(data)}"
            data, status = data[start:end], 206
        return Response(
            data,
            status_code=status,
            media_type="application/octet-stream",
            headers=headers
            | {
                "Content-Disposition": "attachment; filename=\"document.txt\"; filename*=UTF-8''"
                + quote(document.name, safe=""),
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
                "Cache-Control": "private, no-store",
            },
        )

    return router

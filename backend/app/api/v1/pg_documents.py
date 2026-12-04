"""Alpha workspace and document endpoints backed by A2 repositories."""

import hashlib
import logging
import secrets
import unicodedata
from datetime import datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from starlette.concurrency import run_in_threadpool

from app.api.alpha_http import ApiError
from app.api.v1.auth import TextValue, network
from app.api.v1.cursors import CursorBinding, CursorKey, decode_cursor, encode_cursor
from app.api.v1.documents_http import MAX_TXT_BYTES, original_range, txt_too_large
from app.api.v1.memory_documents import Status
from app.api.v1.postgres import document_view, require_workspace, workspace_route, workspace_rows
from app.api.v1.responses import (
    Document,
    DocumentPage,
    Folder,
    FolderList,
    InvitationCreated,
    InvitationList,
    InvitationPreview,
    Member,
    MemberList,
    PreviewBlockPage,
    PreviewInfo,
    Workspace,
    WorkspaceList,
    errors,
)
from app.auth.alpha import Account, digest, now, timestamp
from app.domain.blobs import BlobKey, BlobStorage
from app.domain.common import UNSET
from app.domain.documents import DocumentLimits, DocumentQuery, NewDocument
from app.domain.exceptions import BlobTooLarge, QuotaExceeded
from app.repositories.uow import UnitOfWorkFactory

logger = logging.getLogger(__name__)
BINARY_CONTENT = {
    "application/octet-stream": {
        "schema": {"type": "string", "contentMediaType": "application/octet-stream"}
    }
}


def upload_too_large(max_bytes: int) -> ApiError:
    if max_bytes == MAX_TXT_BYTES:
        return txt_too_large()
    limit = max_bytes // 1024**2
    return ApiError(
        413,
        "file_too_large",
        f"Размер файла превышает {limit} МиБ.",
        details={"max_size_mb": limit},
    )


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[TextValue, Field(min_length=1, max_length=100)]


class WorkspaceVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Annotated[int, Field(ge=1)]


class WorkspacePatch(WorkspaceCreate, WorkspaceVersion):
    pass


class MemberPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["editor", "viewer"]


class TransferOwnershipRequest(WorkspaceVersion):
    new_owner_id: UUID
    password: Annotated[str, Field(min_length=1, max_length=128)]


type Uuid = UUID


def exclusive_union(schema: dict) -> None:
    schema["oneOf"] = schema.pop("anyOf")


NullableBodyUuid = Annotated[Uuid | None, Field(json_schema_extra=exclusive_union)]


class WorkspaceDeleteConfirm(WorkspaceVersion):
    confirm_name: TextValue


class DocumentPatch(WorkspaceVersion):
    filename: Annotated[TextValue, Field(min_length=1, max_length=255)] | None = None
    folder_id: NullableBodyUuid = None


class FolderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[TextValue, Field(min_length=1, max_length=100)]
    parent_id: NullableBodyUuid = None


class FolderPatch(WorkspaceVersion):
    name: Annotated[TextValue, Field(min_length=1, max_length=100)] | None = None
    parent_id: NullableBodyUuid = None


def folder_name(raw: str) -> str:
    name = workspace_name(raw)
    if not name.isprintable() or "/" in name or chr(92) in name:
        raise ApiError(422, "validation_error", "Некорректное имя папки.")
    return name


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["editor", "viewer"]
    expires_in_days: Annotated[int, Field(ge=1, le=7)] = 7


class InvitationToken(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[str, Field(min_length=43, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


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
    *,
    invitation_throttle=None,
    auth=None,
    workspace_delete_days: int = 7,
    allowed_origins: tuple[str, ...] = (),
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

    @router.delete(
        "/workspaces/{workspace_id}",
        operation_id="deleteWorkspace",
        status_code=202,
        response_model=Workspace,
        responses=errors(401, 403, 404, 409, 422),
    )
    def delete_workspace(request: Request, workspace_id: UUID, body: WorkspaceDeleteConfirm):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id, action="workspace.delete")
            uow.workspaces.schedule_deletion(
                workspace_id,
                body.version,
                body.confirm_name,
                days=workspace_delete_days,
            )
            result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
            uow.commit()
            return result

    @router.post(
        "/workspaces/{workspace_id}/restore",
        operation_id="restoreWorkspace",
        response_model=Workspace,
        responses=errors(401, 404, 409),
    )
    def restore_workspace(request: Request, workspace_id: UUID, body: WorkspaceVersion):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            uow.workspaces.restore(workspace_id, body.version)
            result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
            uow.commit()
            return result

    members_path = "/workspaces/{workspace_id}/members"

    def member_view(row):
        return {
            "user": {
                "id": row["user_id"],
                "display_name": row["display_name"],
                "deleted": row["status"] == "deleted",
            },
            "role": row["role"],
            "email": row["email"],
            "joined_at": timestamp(row["created_at"]),
        }

    @router.get(
        members_path,
        operation_id="listMembers",
        response_model=MemberList,
        responses=errors(401, 404),
    )
    def list_members(request: Request, workspace_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id)
            return {"items": [member_view(row) for row in uow.workspaces.members(workspace_id)]}

    @router.patch(
        members_path + "/{user_id}",
        operation_id="changeMemberRole",
        response_model=Member,
        responses=errors(401, 403, 404, 409, 422),
    )
    def change_member_role(request: Request, workspace_id: UUID, user_id: UUID, body: MemberPatch):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id, action="member.change_role")
            row = uow.workspaces.change_member_role(workspace_id, user_id, body.role)
            uow.commit()
            return member_view(row)

    @router.delete(
        members_path + "/{user_id}",
        operation_id="removeMember",
        status_code=204,
        responses=errors(401, 403, 404, 409),
    )
    def remove_member(request: Request, workspace_id: UUID, user_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id, action="member.remove")
            uow.workspaces.remove_member(workspace_id, user_id)
            uow.commit()

    @router.post(
        "/workspaces/{workspace_id}/leave",
        operation_id="leaveWorkspace",
        status_code=204,
        responses=errors(401, 403, 404, 409),
    )
    def leave_workspace(request: Request, workspace_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            if ctx.role == "owner":
                raise ApiError(
                    409,
                    "ownership_transfer_required",
                    "Сначала передай владение.",
                    details={"workspace_ids": [str(workspace_id)]},
                )
            uow.workspaces.remove_member(workspace_id, user, leave=True)
            uow.commit()

    @router.post(
        "/workspaces/{workspace_id}/transfer-ownership",
        operation_id="transferOwnership",
        response_model=Workspace,
        responses=errors(401, 403, 404, 409),
    )
    async def transfer_ownership(
        request: Request, workspace_id: UUID, body: TransferOwnershipRequest
    ):
        user = request.state.session.user_id

        def read_account():
            with factory.begin(user) as uow:
                require_workspace(uow, user, workspace_id, action="workspace.transfer")
                return uow.users.get_by_id(user)

        account = await run_in_threadpool(read_account)
        if auth is None or account is None:
            raise ApiError(403, "forbidden", "Недостаточно прав.")
        await auth.passwords.verify(
            Account(account.email, "", account.password_hash, b""), body.password
        )

        def transfer():
            with factory.begin(user) as uow:
                fresh = auth.lock_user(uow, user)
                if fresh is None or fresh.password_hash != account.password_hash:
                    raise ApiError(401, "invalid_credentials", "Подтверди пароль.")
                uow.workspaces.transfer_versioned(workspace_id, body.new_owner_id, body.version)
                result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
                uow.commit()
                return result

        return await run_in_threadpool(transfer)

    invitations_path = "/workspaces/{workspace_id}/invitations"

    def invitation_view(uow, row):
        inviter = uow.users.get_by_id(row["invited_by"]) if row["invited_by"] else None
        return {
            "id": row["id"],
            "role": row["role"],
            "status": row["status"],
            "invited_by": {
                "id": inviter.id,
                "display_name": inviter.display_name,
                "deleted": inviter.status == "deleted",
            }
            if inviter
            else None,
            "created_at": timestamp(row["created_at"]),
            "expires_at": timestamp(row["expires_at"]),
        }

    @router.get(
        invitations_path,
        operation_id="listInvitations",
        response_model=InvitationList,
        responses=errors(401, 403, 404),
    )
    def list_invitations(request: Request, workspace_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="invitation.manage")
            if ctx.workspace_status != "active":
                raise ApiError(404, "workspace_not_found", "Пространство не найдено.")
            return {
                "items": [
                    invitation_view(uow, row) for row in uow.invitations.list_active(workspace_id)
                ]
            }

    @router.post(
        invitations_path,
        operation_id="createInvitation",
        status_code=201,
        response_model=InvitationCreated,
        responses=errors(401, 403, 404, 409, 422),
    )
    def create_invitation(request: Request, workspace_id: UUID, body: InvitationCreate):
        user = request.state.session.user_id
        origin = request.headers.get("origin")
        if origin not in allowed_origins:
            raise ApiError(403, "forbidden", "Недопустимый origin.")
        token = secrets.token_urlsafe(32)
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="invitation.manage")
            if ctx.workspace_status != "active":
                raise ApiError(409, "workspace_archived", "Пространство в архиве.")
            invitation_id = uow.invitations.create(
                invitation_id=uuid4(),
                workspace_id=workspace_id,
                token_hash=digest(token),
                role=body.role,
                invited_by=user,
                expires_at=timedelta(days=body.expires_in_days),
            )
            row = next(
                row
                for row in uow.invitations.list_active(workspace_id)
                if row["id"] == invitation_id
            )
            result = invitation_view(uow, row)
            uow.commit()
        return result | {"invite_url": f"{origin}/invite#token={token}"}

    @router.delete(
        invitations_path + "/{invitation_id}",
        operation_id="revokeInvitation",
        status_code=204,
        responses=errors(401, 403, 404),
    )
    def revoke_invitation(request: Request, workspace_id: UUID, invitation_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id, action="invitation.manage")
            uow.invitations.revoke(workspace_id, invitation_id)
            uow.commit()

    def throttle_invitation(request: Request):
        if invitation_throttle is None:
            raise ApiError(503, "service_unavailable", "Сервис недоступен.")
        invitation_throttle(f"token:ip:{network(request)}", 20, 3600)
        invitation_throttle(f"invite:user:{request.state.session.user_id}", 20, 3600)

    @router.post(
        "/invitations/lookup",
        operation_id="lookupInvitation",
        response_model=InvitationPreview,
        responses=errors(401, 403, 404, 429),
    )
    def lookup_invitation(request: Request, body: InvitationToken):
        throttle_invitation(request)
        with factory.begin(request.state.session.user_id) as uow:
            row = uow.invitations.lookup(digest(body.token))
            return row | {"expires_at": timestamp(row["expires_at"])}

    @router.post(
        "/invitations/accept",
        operation_id="acceptInvitation",
        response_model=Workspace,
        responses=errors(401, 403, 404, 409, 429),
    )
    def accept_invitation(request: Request, body: InvitationToken):
        throttle_invitation(request)
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            workspace_id = uow.invitations.accept(digest(body.token))
            result = workspace_view(workspace_rows(uow, user, workspace_id)[0])
            uow.commit()
            return result

    folders_path = "/workspaces/{workspace_id}/folders"

    def folder_view(row):
        return {
            key: timestamp(row[key]) if key in ("created_at", "updated_at") else row[key]
            for key in Folder.model_fields
        }

    @router.get(
        folders_path,
        operation_id="listFolders",
        response_model=FolderList,
        responses=errors(401, 404),
    )
    def list_folders(request: Request, workspace_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace_id)
            return {"items": [folder_view(row) for row in uow.folders.list(workspace_id)]}

    @router.post(
        folders_path,
        operation_id="createFolder",
        status_code=201,
        response_model=Folder,
        responses=errors(401, 403, 404, 409, 422),
    )
    def create_folder(request: Request, workspace_id: UUID, body: FolderCreate):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="folder.write")
            row = uow.folders.create(ctx, uuid4(), folder_name(body.name), body.parent_id)
            uow.commit()
            return folder_view(row)

    @router.patch(
        folders_path + "/{folder_id}",
        operation_id="updateFolder",
        response_model=Folder,
        responses=errors(401, 403, 404, 409, 422),
    )
    def update_folder(request: Request, workspace_id: UUID, folder_id: UUID, body: FolderPatch):
        fields = body.model_fields_set
        if fields == {"version"} or ("name" in fields and body.name is None):
            raise ApiError(422, "validation_error", "Укажи изменения папки.")
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="folder.write")
            row = uow.folders.update(
                ctx,
                folder_id,
                body.version,
                name=folder_name(body.name) if body.name else None,
                parent=body.parent_id if "parent_id" in fields else UNSET,
            )
            uow.commit()
            return folder_view(row)

    @router.delete(
        folders_path + "/{folder_id}",
        operation_id="deleteFolder",
        status_code=204,
        responses=errors(401, 403, 404, 409),
    )
    def delete_folder(request: Request, workspace_id: UUID, folder_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="folder.write")
            uow.folders.delete(ctx, folder_id)
            uow.commit()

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
            if isinstance(folder_id, UUID):
                uow.folders.get(workspace_id, folder_id)
            result = uow.documents.list(ctx, query)
        return {
            "items": [document_view(row, ctx) for row in result.items],
            "total": result.total,
            "next_cursor": encode_cursor(result.next_key, binding, secret, now=now())
            if result.next_key
            else None,
        }

    def persist_upload(user, workspace, name, file, request_id, folder_id, fmt, max_bytes):
        prefix = file.read(8192)
        if not prefix:
            raise ApiError(422, "empty_file", "Файл пуст.")
        if (fmt == "pdf" and b"%PDF-" not in prefix[:1024]) or (
            fmt == "docx" and not prefix.startswith(b"PK\x03\x04")
        ):
            raise ApiError(415, "format_mismatch", "Содержимое не соответствует расширению файла.")
        if fmt == "docx":
            try:
                with ZipFile(file) as archive:
                    if "[Content_Types].xml" not in archive.namelist():
                        raise ApiError(415, "format_mismatch", "Файл не является документом DOCX.")
            except BadZipFile:
                # A damaged file with a DOCX signature is reported by the worker.
                pass
            finally:
                file.seek(len(prefix))
        if fmt == "txt" and b"\0" in prefix:
            raise ApiError(422, "validation_error", "TXT-файл содержит двоичные данные.")
        document_id = uuid4()
        key = BlobKey(workspace, document_id, "original")
        with factory.begin(user) as uow:
            require_workspace(uow, user, workspace, action="document.write")
            if folder_id is not None:
                uow.folders.get(workspace, folder_id)
            uow.blobs.reserve(uow, key, workspace, timedelta(hours=1))
            uow.commit()
        try:
            with storage.open_writer(key, max_bytes) as writer:
                writer.write(prefix)
                while chunk := file.read(64 * 1024):
                    writer.write(chunk)
                info = writer.finish()
        except BlobTooLarge as exc:
            raise upload_too_large(max_bytes) from exc
        try:
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace, action="document.write")
                record = uow.documents.create(
                    ctx,
                    NewDocument(document_id, workspace, folder_id, user, name, fmt, info),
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
        name = unicodedata.normalize("NFC", (file.filename or "").strip())
        if not 1 <= len(name) <= 255 or not name.isprintable() or "/" in name or "\\" in name:
            raise ApiError(422, "validation_error", "Некорректное имя файла.")
        fmt = name.rpartition(".")[2].casefold()
        limits_by_format = {"txt": MAX_TXT_BYTES, "pdf": 50 * 1024**2, "docx": 20 * 1024**2}
        if fmt not in limits_by_format or "." not in name:
            raise ApiError(415, "unsupported_format", "Загрузи TXT, PDF или DOCX.")
        max_bytes = limits_by_format[fmt]
        if file.size is not None and file.size > max_bytes:
            raise upload_too_large(max_bytes)
        return await run_in_threadpool(
            persist_upload,
            request.state.session.user_id,
            workspace_id,
            name,
            file.file,
            request.state.request_id,
            folder_id,
            fmt,
            max_bytes,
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

    @router.patch(
        path + "/{document_id}",
        operation_id="updateDocument",
        response_model=Document,
        responses=errors(401, 403, 404, 409, 422),
    )
    def update_document(
        request: Request, workspace_id: UUID, document_id: UUID, body: DocumentPatch
    ):
        fields = body.model_fields_set
        if fields == {"version"} or ("filename" in fields and body.filename is None):
            raise ApiError(422, "validation_error", "Укажи изменения документа.")
        filename = UNSET
        if body.filename is not None:
            filename = unicodedata.normalize("NFC", body.filename.strip())
            if not 1 <= len(filename) <= 255 or not filename.isprintable():
                raise ApiError(422, "validation_error", "Некорректное имя файла.")
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="document.write")
            row = uow.documents.update(
                ctx,
                document_id,
                body.version,
                filename=filename,
                folder_id=body.folder_id if "folder_id" in fields else UNSET,
            )
            uow.commit()
            return document_view(row, ctx)

    @router.post(
        path + "/{document_id}/reprocess",
        operation_id="reprocessDocument",
        status_code=202,
        response_model=Document,
        responses=errors(401, 403, 404, 409),
    )
    def reprocess_document(request: Request, workspace_id: UUID, document_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="document.write")
            row = uow.documents.request_reprocess(uow, ctx, document_id)
            uow.commit()
            return document_view(row, ctx)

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
                "Content-Disposition": (
                    f'attachment; filename="document.{row.format}"; '
                    + "filename*=UTF-8''"
                    + quote(row.filename, safe="")
                ),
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

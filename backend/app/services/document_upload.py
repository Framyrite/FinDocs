"""Validate and publish TXT, PDF, and DOCX uploads without HTTP dependencies."""

import logging
from datetime import timedelta
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from app.domain.blobs import BlobKey
from app.domain.documents import NewDocument
from app.domain.exceptions import BlobTooLarge, QuotaExceeded
from app.services.errors import ServiceError
from app.services.workspace_access import require_workspace

logger = logging.getLogger(__name__)


def persist_upload(
    factory, storage, limits, user, workspace, name, file, request_id, folder_id, fmt, max_bytes
):
    prefix = file.read(8192)
    if not prefix:
        raise ServiceError("empty_file", "Файл пуст.")
    if (fmt == "pdf" and b"%PDF-" not in prefix[:1024]) or (
        fmt == "docx" and not prefix.startswith(b"PK\x03\x04")
    ):
        raise ServiceError("format_mismatch", "Содержимое не соответствует расширению файла.")
    if fmt == "docx":
        try:
            with ZipFile(file) as archive:
                if "[Content_Types].xml" not in archive.namelist():
                    raise ServiceError("format_mismatch", "Файл не является документом DOCX.")
        except BadZipFile:
            pass  # The worker reports damaged files with a DOCX signature.
        finally:
            file.seek(len(prefix))
    if fmt == "txt" and b"\0" in prefix:
        raise ServiceError("validation_error", "TXT-файл содержит двоичные данные.")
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
        limit = max_bytes // 1024**2
        raise ServiceError(
            "file_too_large",
            f"Размер файла превышает {limit} МиБ.",
            details={"max_size_mb": limit},
        ) from exc
    try:
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace, action="document.write")
            record = uow.documents.create(
                ctx, NewDocument(document_id, workspace, folder_id, user, name, fmt, info), limits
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
        try:
            with factory.begin(user) as uow:
                uow.blobs.expire_pending(key)
                uow.commit()
        except Exception:
            logger.warning("Could not expedite GC for rejected upload %s", document_id)
        raise
    return record, ctx

"""Application service for safely publishing uploaded documents."""

import logging
from datetime import timedelta
from uuid import uuid4

from app.api.alpha_http import ApiError
from app.api.v1.documents_http import MAX_TXT_BYTES, txt_too_large
from app.api.v1.postgres import document_view
from app.domain.blobs import BlobKey
from app.domain.documents import NewDocument
from app.domain.exceptions import BlobTooLarge, QuotaExceeded
from app.services.workspace_access import require_workspace

logger = logging.getLogger(__name__)


def persist_upload(factory, storage, limits, user, workspace, name, file, request_id):
    prefix = file.read(8192)
    if not prefix:
        raise ApiError(422, "empty_file", "Файл пуст.")
    if b"\0" in prefix:
        raise ApiError(422, "validation_error", "TXT-файл содержит двоичные данные.")
    document_id = uuid4()
    key = BlobKey(workspace, document_id, "original")
    with factory.begin(user) as uow:
        require_workspace(uow, user, workspace)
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
            ctx = require_workspace(uow, user, workspace)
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
    return document_view(record)

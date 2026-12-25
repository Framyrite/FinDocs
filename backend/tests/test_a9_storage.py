import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import test_a5_chats_scope as storage
from sqlalchemy import text

from app.domain.common import AccessContext
from app.domain.exceptions import IntegrityViolation
from app.repositories.blobs import LocalBlobStorage

uow_factory = storage.uow_factory


def test_storage_refs_match_blob_inventory(uow_factory, tmp_path):
    uid, ws, doc = uuid4(), uuid4(), uuid4()
    with uow_factory.begin() as u:
        assert not hasattr(u, "recovery")
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws,
            email=f"{uid}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="Recovery",
            now=datetime.now(UTC),
        )
        u.commit()
    body = "Проверка"
    run = storage._publish_txt(
        uow_factory,
        LocalBlobStorage(tmp_path),
        AccessContext(uid, ws, "owner", "active"),
        doc,
        "sample.txt",
        body,
    )
    with uow_factory.begin_service() as u:
        refs = [r for r in u.recovery.storage_refs() if r.document_id == doc]
        assert [(r.kind, r.run_id) for r in refs] == [("original", None), ("extracted_text", run)]
        assert all(r.sha256 == hashlib.sha256(body.encode()).hexdigest() for r in refs)
        assert all(r.size_bytes == len(body.encode()) for r in refs)
        u.conn.execute(
            text("UPDATE findocs.blob_objects SET sha256=:bad WHERE storage_key=:k"),
            {"bad": bytes(32), "k": refs[1].key},
        )
        with pytest.raises(IntegrityViolation):
            list(u.recovery.storage_refs())

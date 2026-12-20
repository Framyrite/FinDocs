"""Pinned retrieval remains stable across document and model replacement."""

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import test_a8_embeddings as storage_tests
from test_a5_chats_scope import _publish_txt
from test_a8_embeddings import MODEL, V, _fill_and_activate

from app.domain.chats import WorkspaceScope
from app.domain.common import AccessContext
from app.domain.exceptions import ConflictError, NotFound
from app.repositories.blobs import LocalBlobStorage

uow_factory = storage_tests.uow_factory


@pytest.mark.skipif(os.getenv("FINDOCS_A8_DISPOSABLE") != "1", reason="requires disposable A8 DB")
def test_pinned_run_and_model(uow_factory, tmp_path):
    uid, ws, doc = uuid4(), uuid4(), uuid4()
    ctx = AccessContext(uid, ws, "owner", "active")
    with uow_factory.begin() as u:
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws,
            email=f"{uid}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="Gamma",
            now=datetime.now(UTC),
        )
        u.commit()
    old = _publish_txt(uow_factory, LocalBlobStorage(tmp_path), ctx, doc, "a.txt", "Договор")
    with uow_factory.begin_service() as u:
        u.embeddings.register(MODEL)
        u.embeddings.start_build(1)
        u.commit()
    _fill_and_activate(uow_factory, 1)
    with uow_factory.begin(uid) as u:
        scope = u.scope.resolve(u, ctx, WorkspaceScope())
    _publish_txt(
        uow_factory,
        LocalBlobStorage(tmp_path),
        ctx,
        doc,
        "a.txt",
        "Другой материал",
        previous_run_id=old,
        vectors={1: [V]},
    )
    with uow_factory.begin(uid) as u:
        assert [x.run_id for x in u.embeddings.fts(ctx, scope, "Договор", 5)] == [old]
        assert [x.run_id for x in u.embeddings.vector(ctx, scope, 1, V, 5)] == [old]
    with uow_factory.begin_service() as u:
        u.embeddings.register(replace(MODEL, model_id=2, digest="c" * 64))
        u.embeddings.start_build(2)
        u.commit()
    _fill_and_activate(uow_factory, 2)
    with uow_factory.begin(uid) as u:
        assert [x.run_id for x in u.embeddings.fts(ctx, scope, "Договор", 5)] == [old]
        assert [x.run_id for x in u.embeddings.vector(ctx, scope, 1, V, 5)] == [old]
        missing = replace(scope, documents=(replace(scope.documents[0], run_id=uuid4()),))
        with pytest.raises(ConflictError, match="context_changed"):
            u.embeddings.fts(ctx, missing, "Договор", 5)
    with uow_factory.begin(uuid4()) as u, pytest.raises(NotFound, match="workspace_not_found"):
        u.embeddings.fts(ctx, scope, "Договор", 5)
    with uow_factory.begin(uid) as u:
        assert not u.embeddings.fts(ctx, scope, "несуществующее", 5)
        u.documents.soft_delete(ctx, doc)
        u.commit()
    with uow_factory.begin(uid) as u:
        with pytest.raises(ConflictError, match="context_changed"):
            u.embeddings.fts(ctx, scope, "Договор", 5)
        with pytest.raises(ConflictError, match="context_changed"):
            u.embeddings.vector(ctx, scope, 1, V, 5)

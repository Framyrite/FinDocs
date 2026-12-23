"""Scope reads must retain the statement snapshot across concurrent changes."""

import hashlib
import os
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import test_a8_embeddings as helpers
from sqlalchemy import event, text
from test_a8_embeddings import MODEL, V, _publish_txt

from app.domain.chats import DocumentsScope, FoldersScope, WorkspaceScope
from app.domain.common import AccessContext
from app.repositories.blobs import LocalBlobStorage

uow_factory = helpers.uow_factory


@pytest.mark.skipif(os.getenv("FINDOCS_A8_DISPOSABLE") != "1", reason="requires disposable A8 DB")
def test_scope_uses_one_snapshot(uow_factory, tmp_path):
    uid, ws, doc, folder = (uuid4() for _ in range(4))
    ctx = AccessContext(uid, ws, "owner", "active")
    with uow_factory.begin() as u:
        u.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws,
            email=f"{uid}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=hashlib.sha256(uid.bytes).digest(),
            display_name="Snapshot",
            now=datetime.now(UTC),
        )
        u.commit()
    with uow_factory.begin(uid) as u:
        u.conn.execute(
            text(
                "INSERT INTO findocs.folders (id, workspace_id, name, depth, created_by) "
                "VALUES (:folder, :ws, 'snapshot', 1, :uid)"
            ),
            {"folder": folder, "ws": ws, "uid": uid},
        )
        u.commit()
    storage = LocalBlobStorage(tmp_path)
    run = _publish_txt(uow_factory, storage, ctx, doc, "a.txt", "text", folder_id=folder)
    scopes = (WorkspaceScope(), DocumentsScope((doc,)), FoldersScope((folder,), True))
    old_model = None
    for mid, scope in enumerate(scopes, 1):
        with uow_factory.begin_service() as u:
            u.embeddings.register(replace(MODEL, model_id=mid, digest=f"{mid:064x}"))
            u.embeddings.start_build(mid)
            u.commit()

        fired = False
        new_run = None
        with uow_factory.begin(uid) as u:

            def switch(
                conn,
                cursor,
                statement,
                parameters,
                context,
                executemany,
                model_id=mid,
                previous_model=old_model,
                previous_run=run,
            ):
                nonlocal fired, new_run
                if fired or "findocs.documents" not in statement:
                    return
                fired = True
                model_ids = (model_id,) if previous_model is None else (previous_model, model_id)
                new_run = _publish_txt(
                    uow_factory,
                    storage,
                    ctx,
                    doc,
                    "a.txt",
                    "text",
                    folder_id=folder,
                    previous_run_id=previous_run,
                    vectors={i: [V] for i in model_ids},
                )
                with uow_factory.begin_service() as other:
                    other.embeddings.activate(model_id)
                    other.commit()

            event.listen(u.conn, "after_cursor_execute", switch)
            try:
                resolved = u.scope.resolve(u, ctx, scope)
            finally:
                event.remove(u.conn, "after_cursor_execute", switch)
            assert fired
            assert resolved.documents[0].run_id == run
            assert resolved.embedding_model_id == old_model
        with uow_factory.begin(uid) as u:
            latest = u.scope.resolve(u, ctx, scope)
            assert latest.documents[0].run_id == new_run
            assert latest.embedding_model_id == mid
        run = new_run
        old_model = mid

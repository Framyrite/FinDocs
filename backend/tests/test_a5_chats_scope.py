from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.blobs import BlobKey
from app.domain.chats import (
    CompleteOutcome,
    DocumentsScope,
    FoldersScope,
    GenerationOutput,
    NewSource,
    WorkspaceScope,
)
from app.domain.common import AccessContext
from app.domain.documents import DocumentLimits, NewDocument, ProcessingRunResult
from app.domain.exceptions import ConflictError, NotFound, VersionConflict
from app.domain.jobs import JobLease
from app.domain.processing import Anchor, ExtractedBlock, ExtractedChunk, ProcessingResult
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory


def _sha256(val: str) -> bytes:
    return hashlib.sha256(val.encode("utf-8")).digest()


def _publish_txt(
    uow_factory: UnitOfWorkFactory,
    storage: LocalBlobStorage,
    ctx: AccessContext,
    doc_id,
    filename: str,
    raw_text: str,
    *,
    folder_id=None,
    vectors=None,
    epoch=None,
    previous_run_id=None,
) -> tuple:
    now = datetime.now(UTC)
    if previous_run_id is not None:
        with uow_factory.begin(ctx.user_id) as uow:
            uow.documents.request_reprocess(uow, ctx, doc_id)
            uow.commit()
    else:
        orig_key = BlobKey(ctx.workspace_id, doc_id, "original")
        with uow_factory.begin(ctx.user_id) as uow:
            uow.blobs.reserve(uow, orig_key, ctx.workspace_id, timedelta(hours=1))
            uow.commit()
        with storage.open_writer(orig_key, max_bytes=1024) as w:
            w.write(raw_text.encode("utf-8"))
            orig_info = w.finish()
        with uow_factory.begin(ctx.user_id) as uow:
            uow.documents.create(
                ctx,
                NewDocument(
                    id=doc_id,
                    workspace_id=ctx.workspace_id,
                    folder_id=folder_id,
                    uploaded_by=ctx.user_id,
                    filename=filename,
                    format="txt",
                    blob=orig_info,
                ),
                DocumentLimits(max_documents=20, max_storage_bytes=102400),
            )
            uow.commit()

    run_id = uuid4()
    tok = uuid4()
    with uow_factory.begin_service() as uow:
        jid = uow.conn.execute(
            text(
                "UPDATE findocs.jobs SET status = 'running', lease_token = :tok, "
                "lease_until = :lu, attempts = 1 WHERE document_id = :doc_id "
                "AND kind='process_document' AND status='queued' RETURNING id"
            ),
            {"tok": tok, "lu": now + timedelta(minutes=10), "doc_id": doc_id},
        ).scalar_one()
        uow.commit()

    ext_key = BlobKey(ctx.workspace_id, doc_id, "extracted_text", run_id=run_id)
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, ext_key, ctx.workspace_id, timedelta(hours=1))
        uow.commit()
    with storage.open_writer(ext_key, max_bytes=4096) as w:
        w.write(raw_text.encode("utf-8"))
        ext_info = w.finish()

    res = ProcessingResult(
        document_id=doc_id,
        format="txt",
        extracted_text=raw_text,
        blocks=(
            ExtractedBlock(
                position=0,
                block_type="text",
                content=raw_text,
                start_char=0,
                end_char=len(raw_text),
                anchor=Anchor(kind="txt"),
            ),
        ),
        chunks=(
            ExtractedChunk(
                position=0,
                block_position=0,
                content=raw_text,
                start_char=0,
                end_char=len(raw_text),
                token_count=6,
            ),
        ),
        page_count=None,
        warnings=(),
        parser_name="txt-utf8",
        parser_version="1.0",
        pipeline_version=2,
        tokenizer_sha256="0" * 64,
        chunk_size=350,
        chunk_overlap=50,
    )
    lease = JobLease(
        job_id=jid,
        kind="process_document",
        lease_token=tok,
        attempt=1,
        max_attempts=3,
        lease_until=now + timedelta(minutes=10),
        workspace_id=ctx.workspace_id,
        document_id=doc_id,
        payload={"mode": "reprocess" if previous_run_id else "initial"},
    )
    with uow_factory.begin_service() as uow:
        options = {}
        publisher = uow.processing
        if vectors is not None:
            from app.domain.embeddings import PublishGuard

            version = uow.conn.scalar(
                text("SELECT version FROM findocs.documents WHERE id=:doc"), {"doc": doc_id}
            )
            publisher = uow.embeddings
            if epoch is None:
                epoch = publisher.profiles().epoch
            options["guard"] = PublishGuard(epoch, version, previous_run_id)
        publisher.publish_run(
            uow,
            lease,
            ProcessingRunResult(
                run_id=run_id,
                result=res,
                extracted_text_blob=ext_info,
                embeddings=vectors or {},
                stats={},
            ),
            **options,
        )
        uow.commit()
    return run_id


@pytest.fixture(scope="module")
def uow_factory() -> Iterator[UnitOfWorkFactory]:
    require_db = os.environ.get("FINDOCS_REQUIRE_DB_TESTS") == "1"
    app_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    worker_url = os.environ.get("FINDOCS_TEST_WORKER_DATABASE_URL")
    if not app_url or not worker_url:
        if require_db:
            pytest.fail(
                "FINDOCS_TEST_APP_DATABASE_URL and FINDOCS_TEST_WORKER_DATABASE_URL required"
            )
        pytest.skip("FINDOCS_TEST_APP_DATABASE_URL and FINDOCS_TEST_WORKER_DATABASE_URL required")
    app_engine = create_db_engine(app_url)
    worker_engine = create_db_engine(worker_url)
    try:
        with app_engine.connect() as c1, worker_engine.connect() as c2:
            c1.execute(text("SELECT 1"))
            c2.execute(text("SELECT 1"))
    except Exception as exc:
        app_engine.dispose()
        worker_engine.dispose()
        if require_db or app_url:
            pytest.fail(f"PostgreSQL unavailable: {exc}")
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    yield UnitOfWorkFactory(app_engine, worker_engine)
    app_engine.dispose()
    worker_engine.dispose()


def test_chats_scope_t1_t2_idempotency_isolation_and_redaction(
    uow_factory: UnitOfWorkFactory, tmp_path: Path
) -> None:
    u1, u2 = uuid4(), uuid4()
    ws_id = uuid4()
    doc1, doc2 = uuid4(), uuid4()
    now = datetime.now(UTC)

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=u1,
            workspace_id=uuid4(),
            email=f"a5-1-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Артём",
            now=now,
        )
        uow.users.create_with_personal_workspace(
            user_id=u2,
            workspace_id=uuid4(),
            email=f"a5-2-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("AAAA-BBBB-CCCC-DDDD-EEEE"),
            display_name="Коллега",
            now=now,
        )
        uow.conn.execute(
            text("SELECT set_config('findocs.user_id', :uid, true)"),
            {"uid": str(u1)},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspaces "
                "(id, name, kind, personal_owner_id, status, created_by) "
                "VALUES (:ws, 'Общее', 'shared', NULL, 'active', :u1)"
            ),
            {"ws": ws_id, "u1": u1},
        )
        uow.conn.execute(
            text("INSERT INTO findocs.workspace_usage (workspace_id) VALUES (:ws)"),
            {"ws": ws_id},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by) "
                "VALUES (:ws, :u1, 'owner', :u1)"
            ),
            {"ws": ws_id, "u1": u1},
        )
        uow.conn.execute(
            text(
                "INSERT INTO findocs.workspace_members (workspace_id, user_id, role, added_by) "
                "VALUES (:ws, :u2, 'editor', :u1)"
            ),
            {"ws": ws_id, "u1": u1, "u2": u2},
        )
        uow.commit()

    ctx1 = AccessContext(user_id=u1, workspace_id=ws_id, role="owner", workspace_status="active")
    ctx2 = AccessContext(user_id=u2, workspace_id=ws_id, role="editor", workspace_status="active")
    storage = LocalBlobStorage(tmp_path)

    f_parent, f_child = uuid4(), uuid4()
    with uow_factory.begin(u1) as uow:
        uow.conn.execute(
            text(
                "INSERT INTO findocs.folders "
                "(id, workspace_id, parent_id, name, depth, created_by) "
                "VALUES (:fp, :ws, NULL, 'Договоры', 1, :u1), "
                "(:fc, :ws, :fp, '2026', 2, :u1)"
            ),
            {"fp": f_parent, "fc": f_child, "ws": ws_id, "u1": u1},
        )
        uow.commit()

    t1_txt = "Аренда оплачивается до 5 числа."
    t2_txt = "Штраф за просрочку 0.1% в день."
    run1 = _publish_txt(uow_factory, storage, ctx1, doc1, "arenda.txt", t1_txt, folder_id=f_child)
    _publish_txt(uow_factory, storage, ctx1, doc2, "shtraf.txt", t2_txt)

    # Проверяем FoldersScope одним запросом (подпапки включены/выключены)
    with uow_factory.begin(u1) as uow:
        res_f = uow.scope.resolve(
            uow, ctx1, FoldersScope(folder_ids=(f_parent,), include_subfolders=True)
        )
        assert [d.document_id for d in res_f.documents] == [doc1]
        res_ws = uow.scope.resolve(uow, ctx1, WorkspaceScope())
        assert len(res_ws.documents) == 2
        chunks = uow.processing.chunks_for_scope(ctx1, res_ws)
        assert len(chunks) == 2

    # Чаты: создание, список, update + VersionConflict, изоляция u2
    chat_id = uuid4()
    with uow_factory.begin(u1) as uow:
        uow.chats.create_chat(uow, ctx1, chat_id=chat_id, title="Чат 1")
        uow.commit()

    with pytest.raises(NotFound), uow_factory.begin(u2) as uow:
        uow.chats.get_chat(uow, ctx2, chat_id)
    with uow_factory.begin(u2) as uow:
        assert uow.chats.list_chats(uow, ctx2).items == ()

    with uow_factory.begin(u1) as uow:
        assert len(uow.chats.list_chats(uow, ctx1, q="Чат").items) == 1
        assert uow.chats.list_chats(uow, ctx1, q="Несуществующий").items == ()
        upd = uow.chats.update_chat(uow, ctx1, chat_id, version=1, title="Аренда 2026")
        assert upd.version == 2 and upd.title_source == "user"
        uow.commit()
    with pytest.raises(VersionConflict), uow_factory.begin(u1) as uow:
        uow.chats.update_chat(uow, ctx1, chat_id, version=1, title="Устарело")

    # T1 в отдельной транзакции + конкурентная идемпотентность
    cmid = uuid4()
    barrier = Barrier(2)

    def _try_begin() -> str:
        barrier.wait()
        try:
            with uow_factory.begin(u1) as uow:
                uow.chats.begin_generation(
                    uow,
                    ctx1,
                    chat_id,
                    cmid,
                    "Когда платить?",
                    DocumentsScope(document_ids=(doc1, doc2)),
                    True,
                    _sha256("fp-1"),
                )
                uow.commit()
            return "ok"
        except ConflictError as exc:
            assert exc.code in ("idempotency_conflict", "chat_busy")
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: _try_begin(), range(2)))
    assert sorted(outcomes) == ["conflict", "ok"]

    # T2 в отдельной транзакции: проверка STALE с чужим attempt, затем STORED с настоящим
    with uow_factory.begin(u1) as uow:
        ex = uow.chats.find_by_client_id(uow, ctx1, chat_id, cmid)
        assert ex is not None
        ticket_row = uow.conn.execute(
            text("SELECT id, seq, generation_attempt FROM findocs.chat_messages WHERE id = :aid"),
            {"aid": ex.assistant_message.id},
        ).one()
        stale_ticket = type(
            "T",
            (),
            {
                "user_message_id": ex.user_message.id,
                "assistant_message_id": ex.assistant_message.id,
                "seq": ex.user_message.seq,
                "attempt": uuid4(),
                "is_retry": False,
            },
        )()
        ch1 = [c for c in chunks if c.document_id == doc1][0]
        src_id = uuid4()
        out = GenerationOutput(
            answer_status="answered",
            content="До 5 числа.",
            context=res_ws.documents,
            sources=(
                NewSource(
                    id=src_id,
                    document_id=doc1,
                    run_id=run1,
                    block_id=ch1.block_id,
                    chunk_id=ch1.chunk_id,
                    filename_snapshot="arenda.txt",
                    format="txt",
                    quote=t1_txt,
                    start_char=ch1.start_char,
                    end_char=ch1.end_char,
                    anchor=ch1.anchor,
                    retriever="lexical",
                    score=1.0,
                ),
            ),
            meta={"llm_model": "mock"},
        )
        assert uow.chats.complete_generation(uow, ctx1, stale_ticket, out) == CompleteOutcome.STALE

        good_ticket = type(
            "T",
            (),
            {
                "user_message_id": ex.user_message.id,
                "assistant_message_id": ex.assistant_message.id,
                "seq": ex.user_message.seq,
                "attempt": ticket_row.generation_attempt,
                "is_retry": False,
            },
        )()
        assert uow.chats.complete_generation(uow, ctx1, good_ticket, out) == CompleteOutcome.STORED
        uow.commit()

    # Удаляем doc2 (один из двух в контексте) -> ответ и все его источники скрываются
    with uow_factory.begin(u1) as uow:
        uow.documents.soft_delete(ctx1, doc2)
        uow.commit()

    with uow_factory.begin(u1) as uow:
        page = uow.chats.list_messages(uow, ctx1, chat_id, limit=10, before=None)
        assert page.items[1].redacted is True
        assert page.items[1].sources == ()
        with pytest.raises(NotFound):
            uow.chats.get_source(uow, ctx1, chat_id, page.items[1].id, src_id)

    # Проверяем CONTEXT_CHANGED при удалении документа между T1 и T2
    with uow_factory.begin(u1) as uow:
        t_ctx = uow.chats.begin_generation(
            uow, ctx1, chat_id, uuid4(), "Вопрос 2", DocumentsScope((doc1,)), False, _sha256("fp2")
        )
        uow.commit()
    with uow_factory.begin(u1) as uow:
        uow.documents.soft_delete(ctx1, doc1)
        uow.commit()
    with uow_factory.begin(u1) as uow:
        res_doc1_only = tuple(d for d in res_ws.documents if d.document_id == doc1)
        cc_out = uow.chats.complete_generation(
            uow,
            ctx1,
            t_ctx,
            GenerationOutput(
                answer_status="answered",
                content="Не должен сохраниться",
                context=res_doc1_only,
                sources=(),
                meta={},
            ),
        )
        assert cc_out == CompleteOutcome.CONTEXT_CHANGED
        uow.commit()

    # delete_chat -> запись в deletion_journal (читаем под findocs_worker)
    with uow_factory.begin(u1) as uow:
        uow.chats.delete_chat(uow, ctx1, chat_id)
        uow.commit()
    with uow_factory.begin_service() as uow:
        dj = uow.conn.execute(
            text(
                "SELECT action FROM findocs.deletion_journal "
                "WHERE entity_type = 'chat' AND entity_id = :cid"
            ),
            {"cid": chat_id},
        ).scalar_one()
        assert dj == "deleted"

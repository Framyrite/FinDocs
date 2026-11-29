from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.domain.blobs import BlobKey
from app.domain.chats import (
    CompleteOutcome,
    DocumentsScope,
    GenerationOutput,
    NewSource,
    WorkspaceScope,
)
from app.domain.common import AccessContext
from app.domain.documents import DocumentLimits, NewDocument, ProcessingRunResult
from app.domain.exceptions import ConflictError
from app.domain.jobs import JobLease
from app.domain.processing import Anchor, ExtractedBlock, ExtractedChunk, ProcessingResult
from app.repositories.blobs import LocalBlobStorage
from app.repositories.db import create_db_engine
from app.repositories.uow import UnitOfWorkFactory


def _sha256(val: str) -> bytes:
    return hashlib.sha256(val.encode("utf-8")).digest()


@pytest.fixture(scope="module")
def uow_factory() -> Iterator[UnitOfWorkFactory]:
    app_url = os.environ.get("FINDOCS_TEST_APP_DATABASE_URL")
    worker_url = os.environ.get("FINDOCS_TEST_WORKER_DATABASE_URL")
    if not app_url or not worker_url:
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
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    yield UnitOfWorkFactory(app_engine, worker_engine)
    app_engine.dispose()
    worker_engine.dispose()


def test_scope_chats_generation_and_redaction(
    uow_factory: UnitOfWorkFactory, tmp_path: Path
) -> None:
    uid = uuid4()
    ws_id = uuid4()
    doc_id = uuid4()
    now = datetime.now(UTC)
    raw_text = "Аренда оплачивается до 5 числа каждого месяца."

    with uow_factory.begin() as uow:
        uow.users.create_with_personal_workspace(
            user_id=uid,
            workspace_id=ws_id,
            email=f"a5-{uuid4().hex[:8]}@findocs.example",
            password_hash="argon2id$demo",
            recovery_code_hash=_sha256("K7QM-2XRT-9WHE-4NPA-C8VD"),
            display_name="Артём",
            now=now,
        )
        uow.commit()

    ctx = AccessContext(user_id=uid, workspace_id=ws_id, role="owner", workspace_status="active")
    storage = LocalBlobStorage(tmp_path)
    orig_key = BlobKey(ws_id, doc_id, "original")

    with uow_factory.begin(uid) as uow:
        uow.blobs.reserve(uow, orig_key, ws_id, timedelta(hours=1))
        uow.commit()
    with storage.open_writer(orig_key, max_bytes=1024) as w:
        w.write(raw_text.encode("utf-8"))
        orig_info = w.finish()

    with uow_factory.begin(uid) as uow:
        uow.documents.create(
            ctx,
            NewDocument(
                id=doc_id,
                workspace_id=ws_id,
                folder_id=None,
                uploaded_by=uid,
                filename="arenda.txt",
                format="txt",
                blob=orig_info,
            ),
            DocumentLimits(max_documents=10, max_storage_bytes=102400),
        )
        uow.commit()

    run_id = uuid4()
    lease = (
        uow_factory.begin_service().__enter__().jobs.claim("w-a5", frozenset({"process_document"}))
    )
    assert lease is not None
    # Если захватилась чужая старая задача, принудительно выставим аренду нашей
    if lease.document_id != doc_id:
        with uow_factory.begin_service() as uow:
            tok = uuid4()
            jid = uow.conn.execute(
                text(
                    "UPDATE findocs.jobs SET status = 'running', lease_token = :tok, "
                    "lease_until = :lu, attempts = 1 WHERE document_id = :doc_id RETURNING id"
                ),
                {"tok": tok, "lu": now + timedelta(minutes=5), "doc_id": doc_id},
            ).scalar_one()
            uow.commit()
        lease = JobLease(
            job_id=jid,
            kind="process_document",
            lease_token=tok,
            attempt=1,
            max_attempts=3,
            lease_until=now + timedelta(minutes=5),
            workspace_id=ws_id,
            document_id=doc_id,
            payload={"mode": "initial"},
        )

    ext_key = BlobKey(ws_id, doc_id, "extracted_text", run_id=run_id)
    with uow_factory.begin_service() as uow:
        uow.blobs.reserve(uow, ext_key, ws_id, timedelta(hours=1))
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
                token_count=7,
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
    with uow_factory.begin_service() as uow:
        uow.processing.publish_run(
            uow,
            lease,
            ProcessingRunResult(
                run_id=run_id,
                result=res,
                extracted_text_blob=ext_info,
                embeddings={},
                stats={"blocks": 1, "chunks": 1},
            ),
        )
        uow.commit()

    # 1. ScopeResolver + chunks_for_scope
    with uow_factory.begin(uid) as uow:
        resolved = uow.scope.resolve(uow, ctx, WorkspaceScope())
        assert len(resolved.documents) == 1
        chunks = uow.processing.chunks_for_scope(ctx, resolved)
        assert len(chunks) == 1 and chunks[0].content == raw_text

        # 2. Chat T1 -> busy -> T2 -> history
        chat_id = uuid4()
        uow.chats.create_chat(uow, ctx, chat_id=chat_id, title="Тест чат")
        cmid = uuid4()
        ticket = uow.chats.begin_generation(
            uow,
            ctx,
            chat_id,
            cmid,
            "Когда платить?",
            DocumentsScope(document_ids=(doc_id,)),
            True,
            _sha256("fp-1"),
        )
        with pytest.raises(ConflictError) as busy_exc:
            uow.chats.begin_generation(
                uow, ctx, chat_id, uuid4(), "Ещё вопрос", WorkspaceScope(), False, _sha256("fp-2")
            )
        assert busy_exc.value.code == "chat_busy"

        ch = chunks[0]
        outcome = uow.chats.complete_generation(
            uow,
            ctx,
            ticket,
            GenerationOutput(
                answer_status="answered",
                content="До 5 числа каждого месяца.",
                context=resolved.documents,
                sources=(
                    NewSource(
                        id=uuid4(),
                        document_id=doc_id,
                        run_id=run_id,
                        block_id=ch.block_id,
                        chunk_id=ch.chunk_id,
                        filename_snapshot="arenda.txt",
                        format="txt",
                        quote=raw_text,
                        start_char=ch.start_char,
                        end_char=ch.end_char,
                        anchor=ch.anchor,
                        retriever="lexical",
                        score=1.0,
                    ),
                ),
                meta={"llm_model": "mock"},
            ),
        )
        assert outcome == CompleteOutcome.STORED
        uow.commit()

    with uow_factory.begin(uid) as uow:
        hist = uow.chats.history_candidates(uow, ctx, chat_id, before_seq=10)
        assert len(hist) == 1
        page = uow.chats.list_messages(uow, ctx, chat_id, limit=10, before=None)
        assert len(page.items) == 2 and page.items[1].redacted is False

        # 3. Удаляем документ -> ответ скрывается при чтении и пропадает из истории
        uow.documents.soft_delete(ctx, doc_id)
        uow.commit()

    with uow_factory.begin(uid) as uow:
        assert uow.chats.history_candidates(uow, ctx, chat_id, before_seq=10) == ()
        page2 = uow.chats.list_messages(uow, ctx, chat_id, limit=10, before=None)
        assert page2.items[1].redacted is True
        assert page2.items[1].content == ""
        assert page2.items[1].sources == ()

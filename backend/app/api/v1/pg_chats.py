"""Private Alpha chats backed by A5 transaction boundaries."""

import asyncio
from dataclasses import asdict, replace
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from app.api.alpha_http import ApiError
from app.api.v1.auth import TextValue
from app.api.v1.cursors import CursorBinding, decode_cursor, encode_cursor
from app.api.v1.memory_chats import ChatCreate, ChatPatch
from app.api.v1.pg_chat_inputs import Question
from app.api.v1.postgres import require_workspace, workspace_route
from app.api.v1.responses import Chat, ChatPage, MessageExchange, MessagePage, SourceDetail, errors
from app.auth.alpha import now, timestamp
from app.chat.alpha_requests import (
    Scope,
    ScopeInputError,
    history_dependencies,
    normalize_question,
    should_expand_search,
)
from app.chat.alpha_sources import build_alpha_sources
from app.domain.blobs import BlobKey
from app.domain.chats import (
    CompleteOutcome,
    DocumentsScope,
    GenerationOutput,
    NewSource,
    WorkspaceScope,
)
from app.domain.common import UNSET
from app.domain.exceptions import NotFound, StorageUnavailable
from app.llm.errors import LLMTimeout, LLMUnavailable
from app.llm.generation import ContextFragment, GenerationRequest, HistoryTurn, bounded_fragments
from app.retrieval.lexical import rank_texts


def chat_view(row):
    fields = asdict(row)
    del fields["owner_id"]
    for field in ("created_at", "updated_at", "last_message_at"):
        fields[field] = timestamp(fields[field]) if fields[field] else None
    return fields


def source_view(row):
    fields = asdict(row)
    del fields["anchor"]
    anchor = row.anchor
    table = {"table": anchor.table, "row": anchor.row} if anchor.table and anchor.row else None
    if anchor.kind == "pdf":
        fields["location"] = {"kind": "pdf", "page": anchor.page, "table": table}
        fields["location_label"] = f"стр. {anchor.page}"
    elif anchor.kind == "docx":
        fields["location"] = {
            "kind": "docx",
            "paragraph": anchor.paragraph,
            "section": anchor.section,
            "table": table,
        }
        fields["location_label"] = (
            f"таблица {anchor.table}, строка {anchor.row}" if table else f"абзац {anchor.paragraph}"
        )
    else:
        fields["location"] = {"kind": "txt", "start_char": row.start_char, "end_char": row.end_char}
        fields["location_label"] = f"символы {row.start_char}–{row.end_char}"
    return fields


def message_view(row):
    payload = {
        "id": row.id,
        "seq": row.seq,
        "role": row.role,
        "content": row.content,
        "created_at": timestamp(row.created_at),
    }
    if row.role == "user":
        return payload | {"scope": row.scope, "use_history": row.use_history}
    return payload | {
        "updated_at": timestamp(row.updated_at),
        "reply_to_id": row.reply_to_id,
        "generation_status": row.generation_status,
        "status": row.answer_status,
        "redacted": row.redacted,
        "sources": [source_view(item) for item in row.sources],
        "error": {"code": row.error_code, "message": "Генерация не завершилась."}
        if row.error_code
        else None,
    }


def select_recent_history(candidates, allowed):
    history, budget = [], 1500
    # The repository returns chronological order; prioritize the newest turn.
    for turn in reversed(candidates):
        size = len(turn.question) + len(turn.answer)
        if size <= budget and set(turn.context_document_ids) <= allowed:
            history.append((HistoryTurn(turn.question, turn.answer), turn.context_document_ids))
            budget -= size
    return history


def title(value):
    if value is None or not value.strip():
        raise ApiError(422, "validation_error", "Укажи заголовок чата.")
    return value.strip()


def build_pg_chat_routes(factory, storage, llm, secret: bytes, concurrency: int = 1) -> APIRouter:
    router = APIRouter(route_class=workspace_route(factory))
    base = "/workspaces/{workspace_id}/chats"
    path = base + "/{chat_id}"
    semaphore = asyncio.Semaphore(concurrency)

    def cursor_key(cursor, binding):
        return decode_cursor(cursor, binding, secret, now=now()) if cursor is not None else None

    def page(result, binding, serialize):
        return {
            "items": [serialize(row) for row in result.items],
            "next_cursor": encode_cursor(result.next_key, binding, secret, now=now())
            if result.next_key
            else None,
        }

    @router.get(
        base,
        operation_id="listChats",
        response_model=ChatPage,
        responses=errors(400, 401, 404, 422),
    )
    def list_chats(
        request: Request,
        workspace_id: UUID,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
        status: Literal["active", "archived"] = "active",
        q: Annotated[TextValue | None, Query(min_length=1, max_length=100)] = None,
    ):
        user = request.state.session.user_id
        binding = CursorBinding("listChats", workspace_id, repr((q, status)), "last", "desc")
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            result = uow.chats.list_chats(
                uow, ctx, q=q, status=status, limit=limit, after=cursor_key(cursor, binding)
            )
        return page(result, binding, chat_view)

    @router.post(
        base,
        operation_id="createChat",
        status_code=201,
        response_model=Chat,
        responses=errors(401, 403, 404, 409, 422),
    )
    def create(request: Request, workspace_id: UUID, body: ChatCreate):
        user = request.state.session.user_id
        custom = "title" in body.model_fields_set
        name = title(body.title) if custom else "Новый чат"
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="chat.write")
            row = uow.chats.create_chat(
                uow,
                ctx,
                chat_id=uuid4(),
                title=name,
                title_source="user" if custom else "default",
            )
            uow.commit()
        return chat_view(row)

    @router.get(path, operation_id="getChat", response_model=Chat, responses=errors(401, 404, 422))
    def get(request: Request, workspace_id: UUID, chat_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            return chat_view(
                uow.chats.get_chat(uow, require_workspace(uow, user, workspace_id), chat_id)
            )

    @router.patch(
        path,
        operation_id="updateChat",
        response_model=Chat,
        responses=errors(401, 403, 404, 409, 422),
    )
    def patch(request: Request, workspace_id: UUID, chat_id: UUID, body: ChatPatch):
        user, fields = request.state.session.user_id, body.model_fields_set
        if fields == {"version"} or ("status" in fields and body.status is None):
            raise ApiError(422, "validation_error", "Укажи изменения.")
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="chat.write")
            row = uow.chats.update_chat(
                uow,
                ctx,
                chat_id,
                body.version,
                title=title(body.title) if "title" in fields else UNSET,
                status=body.status if "status" in fields else UNSET,
            )
            uow.commit()
        return chat_view(row)

    @router.delete(
        path, operation_id="deleteChat", status_code=204, responses=errors(401, 403, 404, 422)
    )
    def delete(request: Request, workspace_id: UUID, chat_id: UUID):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            uow.chats.delete_chat(uow, require_workspace(uow, user, workspace_id), chat_id)
            uow.commit()

    @router.get(
        path + "/messages",
        operation_id="listMessages",
        response_model=MessagePage,
        responses=errors(400, 401, 404, 422),
    )
    def messages(
        request: Request,
        workspace_id: UUID,
        chat_id: UUID,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
    ):
        user = request.state.session.user_id
        binding = CursorBinding("listMessages", workspace_id, str(chat_id), "seq", "desc")
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            result = uow.chats.list_messages(uow, ctx, chat_id, limit, cursor_key(cursor, binding))
        return page(result, binding, message_view)

    @router.get(
        path + "/messages/{message_id}/sources/{source_id}",
        operation_id="getSource",
        response_model=SourceDetail,
        responses=errors(410, 401, 404, 422),
    )
    def source(
        request: Request, workspace_id: UUID, chat_id: UUID, message_id: UUID, source_id: UUID
    ):
        user = request.state.session.user_id
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            row = uow.chats.get_source(uow, ctx, chat_id, message_id, source_id)
            context = uow.chats.source_context(row)
        return source_view(row) | {"context": context}

    @router.post(
        path + "/messages",
        operation_id="askQuestion",
        status_code=201,
        response_model=MessageExchange,
        responses=errors(401, 403, 404, 409, 422, 429, 503, 504)
        | {200: {"description": "Сохранённый результат", "model": MessageExchange}},
    )
    async def ask(
        request: Request, response: Response, workspace_id: UUID, chat_id: UUID, body: Question
    ):
        user = request.state.session.user_id
        selection = body.scope
        if selection is None:
            scope = None
        elif selection.type == "folders":
            raise ApiError(422, "validation_error", "Недопустимая область поиска.")
        elif selection.type == "documents":
            scope = Scope("documents", tuple(selection.document_ids or ()))
        else:
            scope = Scope("workspace")
        try:
            normalized = normalize_question(body.question, scope, body.use_history)
        except ScopeInputError as exc:
            raise ApiError(
                422,
                exc.code,
                str(exc),
                details={"max_length": 2000} if exc.code == "question_too_long" else None,
            ) from exc

        repo_scope = (
            WorkspaceScope()
            if normalized.scope.type == "workspace"
            else DocumentsScope(normalized.scope.document_ids)
        )
        key, fingerprint = body.client_message_id, normalized.fingerprint()

        def serialize(uow, ctx, exchange):
            return {
                "chat": chat_view(uow.chats.get_chat(uow, ctx, chat_id)),
                "user_message": message_view(exchange.user_message),
                "assistant_message": message_view(exchange.assistant_message),
            }

        def lock_chat(uow):
            # Keep replay reads consistent with retries and chat deletion.
            row = uow.conn.execute(
                text("""
                    SELECT id FROM findocs.chats
                    WHERE id=:id AND workspace_id=:ws AND owner_id=:owner FOR UPDATE
                    """),
                {"id": chat_id, "ws": workspace_id, "owner": user},
            ).one_or_none()
            if row is None:
                raise NotFound("chat_not_found", "Чат не найден.")

        def begin():
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace_id, action="chat.ask")
                lock_chat(uow)
                chat = uow.chats.get_chat(uow, ctx, chat_id)
                previous = uow.chats.find_by_client_id(uow, ctx, chat_id, key)
                if previous:
                    if previous.request_fingerprint != fingerprint:
                        raise ApiError(422, "idempotency_mismatch", "Параметры повтора изменились.")
                    status = previous.assistant_message.generation_status
                    if status == "completed":
                        return serialize(uow, ctx, previous), None, None
                    if status == "pending":
                        raise ApiError(
                            409,
                            "message_in_progress",
                            "Ответ готовится.",
                            details={"retry_after_seconds": 1},
                        )
                if chat.status != "active":
                    raise ApiError(409, "chat_archived", "Чат в архиве.")
                if chat.generating:
                    raise ApiError(
                        409,
                        "chat_busy",
                        "Чат уже готовит ответ.",
                        details={"retry_after_seconds": 1},
                    )
                resolved = uow.scope.resolve(uow, ctx, repo_scope)
                if previous:
                    ticket = uow.chats.retry_generation(uow, ctx, chat_id, key)
                else:
                    ticket = uow.chats.begin_generation(
                        uow,
                        ctx,
                        chat_id,
                        key,
                        normalized.question,
                        repo_scope,
                        body.use_history,
                        fingerprint,
                    )
                if ticket.seq == 1 and chat.title_source == "default":
                    question = normalized.question
                    cut = question[:60]
                    if len(question) > 60 and not question[60].isspace():
                        cut = cut.rsplit(maxsplit=1)[0] if " " in cut else cut
                    uow.conn.execute(
                        text("""
                            UPDATE findocs.chats SET title=:title, title_source='auto'
                            WHERE id=:id AND title_source='default'
                            """),
                        {"id": chat_id, "title": cut.rstrip()},
                    )
                uow.commit()
                return None, ticket, resolved

        replay, ticket, resolved = await run_in_threadpool(begin)
        if replay is not None:
            response.status_code = 200
            return replay

        def generate():
            allowed = {row.document_id: row for row in resolved.documents}
            history = []
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace_id)
                chunks = uow.processing.chunks_for_scope(ctx, resolved)
                if body.use_history:
                    candidates = uow.chats.history_candidates(uow, ctx, chat_id, ticket.seq)
                    history = select_recent_history(candidates, allowed.keys())
            query = normalized.question
            expanded = bool(history and should_expand_search(query))
            if expanded:
                query += " " + history[0][0].question
            chunks = sorted(chunks, key=lambda row: (row.document_id, row.position))
            ranked = [
                replace(chunks[match.index], score=match.coverage)
                for match in rank_texts(query, (chunk.content for chunk in chunks))
            ]
            if not ranked:
                searched = history_dependencies(history, (), used_for_search=expanded)
                return GenerationOutput(
                    "insufficient_info",
                    "Недостаточно информации.",
                    tuple(allowed[did] for did in sorted(searched)),
                    (),
                    {},
                )
            fragments = tuple(
                ContextFragment(f"F{i}", row, allowed[row.document_id].filename)
                for i, row in enumerate(ranked, start=1)
            )
            prompt = GenerationRequest(
                normalized.question,
                bounded_fragments(fragments, query),
                tuple(turn for turn, _ in reversed(history)),
            )
            prepare = getattr(llm, "prepare_generation", None)
            if prepare is not None:
                prompt = prepare(prompt)
            fragments = prompt.fragments
            result = llm.generate(prompt)
            extracted = {}
            used_history = history_dependencies(
                history,
                prompt.history if fragments else (),
                used_for_search=expanded,
            )
            context = used_history | {frag.chunk.document_id for frag in fragments}
            for frag in fragments:
                doc = frag.chunk
                if doc.run_id not in extracted:
                    try:
                        with storage.open(
                            BlobKey(workspace_id, doc.document_id, "extracted_text", doc.run_id)
                        ) as file:
                            extracted[doc.run_id] = file.read().decode()
                    except NotFound as exc:
                        with factory.begin(user) as uow:
                            ctx = require_workspace(uow, user, workspace_id)
                            try:
                                uow.documents.get(ctx, doc.document_id)
                            except NotFound:
                                # Send the context to T2 so it persists context_changed under its
                                # normal locks. A removed document cannot re-enter this Alpha scope.
                                return GenerationOutput(
                                    "insufficient_info",
                                    "",
                                    tuple(allowed[did] for did in sorted(context)),
                                    (),
                                    {},
                                )
                        raise StorageUnavailable("blob_missing") from exc
            citations = build_alpha_sources(
                prompt,
                result,
                extracted,
                {item.document_id: item.filename for item in allowed.values()},
            )
            chunks_by_id = {frag.chunk.chunk_id: frag.chunk for frag in fragments}
            sources = tuple(
                NewSource(
                    row.id,
                    row.document_id,
                    row.run_id,
                    row.block_id,
                    row.chunk_id,
                    row.filename,
                    row.format,
                    row.quote,
                    row.start_char,
                    row.end_char,
                    chunks_by_id[row.chunk_id].anchor,
                    "lexical",
                    chunks_by_id[row.chunk_id].score,
                )
                for row in citations
            )
            return GenerationOutput(
                "answered" if sources else "insufficient_info",
                result.answer if sources else "Недостаточно информации.",
                tuple(allowed[did] for did in sorted(context)),
                sources,
                {},
            )

        details = {"assistant_message_id": str(ticket.assistant_message_id)}

        def model_error(code):
            return ApiError(
                504 if code == "llm_timeout" else 503, code, "Модель недоступна.", details=details
            )

        def finish(output=None, error=None):
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace_id)
                if error is not None:
                    outcome = uow.chats.fail_generation(uow, ctx, ticket, error)
                else:
                    outcome = uow.chats.complete_generation(uow, ctx, ticket, output)
                uow.commit()
            if outcome == CompleteOutcome.CONTEXT_CHANGED:
                raise ApiError(
                    409, "context_changed", "Документы контекста изменились.", details=details
                )
            if error is not None and outcome == CompleteOutcome.STORED:
                return None
            with factory.begin(user) as uow:
                ctx = require_workspace(uow, user, workspace_id)
                lock_chat(uow)
                exchange = uow.chats.find_by_client_id(uow, ctx, chat_id, key)
                if exchange is None:
                    raise NotFound("message_not_found", "Сообщение не найдено.")
                message = exchange.assistant_message
                if message.generation_status == "completed":
                    status = 200 if outcome == CompleteOutcome.STALE else 201
                    return serialize(uow, ctx, exchange), status
                if message.generation_status == "pending":
                    raise ApiError(
                        409,
                        "message_in_progress",
                        "Ответ готовится.",
                        details={"retry_after_seconds": 1},
                    )
                if message.error_code in ("llm_unavailable", "llm_timeout"):
                    raise model_error(message.error_code)
                raise ApiError(
                    503,
                    "service_unavailable",
                    "Генерация прервана. Повтори запрос с тем же client_message_id.",
                    details=details,
                )

        try:
            try:
                await asyncio.wait_for(semaphore.acquire(), timeout=5)
            except TimeoutError as exc:
                raise ApiError(
                    429,
                    "too_many_requests",
                    "Очередь генерации занята.",
                    headers={"Retry-After": "5"},
                ) from exc
            try:
                output = await run_in_threadpool(generate)
            finally:
                semaphore.release()
        except LLMUnavailable as exc:
            code = "llm_timeout" if isinstance(exc, LLMTimeout) else "llm_unavailable"
            result = await run_in_threadpool(finish, None, code)
            if result is None:
                raise model_error(code) from exc
        except Exception:
            result = await run_in_threadpool(finish, None, "generation_interrupted")
            if result is None:
                raise
        else:
            result = await run_in_threadpool(finish, output)
        exchange, response.status_code = result
        return exchange

    return router

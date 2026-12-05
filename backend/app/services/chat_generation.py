"""Application service for an Alpha chat generation."""

import asyncio
from dataclasses import replace

from starlette.concurrency import run_in_threadpool

from app.api.alpha_http import ApiError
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
from app.domain.exceptions import NotFound, StorageUnavailable
from app.llm.errors import LLMTimeout, LLMUnavailable
from app.llm.generation import (
    AlphaLLMAdapter,
    ContextFragment,
    GenerationRequest,
    bounded_fragments,
)
from app.retrieval.lexical import rank_texts
from app.services.workspace_access import require_workspace


async def ask_question(
    factory,
    storage,
    llm: AlphaLLMAdapter,
    semaphore,
    request,
    response,
    workspace_id,
    chat_id,
    body,
    chat_view,
    message_view,
    select_recent_history,
    history_turns,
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

    def begin():
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            uow.chats.lock_for_replay(ctx, chat_id)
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
                uow.chats.set_auto_title(chat_id, cut.rstrip())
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
            if body.use_history and history_turns:
                candidates = uow.chats.history_candidates(uow, ctx, chat_id, ticket.seq)
                history = select_recent_history(candidates, allowed.keys())[:history_turns]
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
        prompt = llm.prepare_generation(prompt)
        fragments = prompt.fragments
        result = llm.generate_prepared(prompt)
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
            uow.chats.lock_for_replay(ctx, chat_id)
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

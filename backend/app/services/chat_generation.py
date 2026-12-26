"""Application service for an Alpha chat generation."""

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import UUID

from anyio.to_thread import run_sync
from sqlalchemy.exc import OperationalError

from app import metrics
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
    ChatRecord,
    CompleteOutcome,
    DocumentsScope,
    FoldersScope,
    GenerationOutput,
    NewSource,
    StoredExchange,
    WorkspaceScope,
)
from app.domain.exceptions import ConflictError, NotFound, StorageUnavailable
from app.llm.errors import LLMTimeout, LLMUnavailable
from app.llm.generation import (
    AlphaLLMAdapter,
    ContextFragment,
    GenerationRequest,
    HistoryTurn,
    bounded_fragments,
)
from app.retrieval.gamma import pinned_profile
from app.retrieval.gamma import retrieve as run_search
from app.retrieval.lexical import TOP_K
from app.services.errors import ServiceError
from app.services.workspace_access import require_workspace


@dataclass(frozen=True, slots=True)
class AskCommand:
    user_id: UUID
    workspace_id: UUID
    chat_id: UUID
    client_message_id: UUID
    question: str
    scope: Scope | None
    use_history: bool


@dataclass(frozen=True, slots=True)
class AskResult:
    chat: ChatRecord
    exchange: StoredExchange
    replayed: bool


def select_recent_history(candidates, allowed):
    history, budget = [], 1500
    for turn in reversed(candidates):
        size = len(turn.question) + len(turn.answer)
        if size <= budget and set(turn.context_document_ids) <= allowed:
            history.append((HistoryTurn(turn.question, turn.answer), turn.context_document_ids))
            budget -= size
    return history


class GenerationLimit:
    """One event loop per API process. No user can fill the shared wait queue."""

    def __init__(self, concurrency):
        self.capacity = concurrency
        self.shared = asyncio.Semaphore(concurrency)
        self.active = Counter()

    @asynccontextmanager
    async def slot(self, user):
        if self.active[user] >= self.capacity:
            raise ServiceError("too_many_requests", "Уже выполняется генерация.", retry_after=5)
        self.active[user] += 1
        try:
            try:
                await asyncio.wait_for(self.shared.acquire(), timeout=5)
            except TimeoutError as exc:
                raise ServiceError(
                    "too_many_requests", "Очередь генерации занята.", retry_after=5
                ) from exc
            try:
                yield
            finally:
                self.shared.release()
        finally:
            self.active[user] -= 1
            if not self.active[user]:
                del self.active[user]


async def ask_question(
    factory,
    storage,
    llm: AlphaLLMAdapter,
    semaphore: GenerationLimit,
    command: AskCommand,
    history_turns: int,
    *,
    providers=None,
    mode="lexical",
    check_session=None,
) -> AskResult:
    user, workspace_id, chat_id = command.user_id, command.workspace_id, command.chat_id
    try:
        normalized = normalize_question(command.question, command.scope, command.use_history)
    except ScopeInputError as exc:
        raise ServiceError(
            exc.code,
            str(exc),
            details={"max_length": 2000} if exc.code == "question_too_long" else None,
        ) from exc

    if normalized.scope.type == "workspace":
        repo_scope = WorkspaceScope()
    elif normalized.scope.type == "folders":
        repo_scope = FoldersScope(normalized.scope.folder_ids, normalized.scope.include_subfolders)
    else:
        repo_scope = DocumentsScope(normalized.scope.document_ids)
    key, fingerprint = command.client_message_id, normalized.fingerprint()

    def package(uow, ctx, exchange, replayed):
        return AskResult(uow.chats.get_chat(uow, ctx, chat_id), exchange, replayed)

    def begin():
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id, action="chat.ask")
            uow.chats.lock_for_replay(ctx, chat_id)
            chat = uow.chats.get_chat(uow, ctx, chat_id)
            previous = uow.chats.find_by_client_id(uow, ctx, chat_id, key)
            if previous:
                if previous.request_fingerprint != fingerprint:
                    raise ServiceError("idempotency_mismatch", "Параметры повтора изменились.")
                status = previous.assistant_message.generation_status
                if status == "completed":
                    return package(uow, ctx, previous, True), None, None
                if status == "pending":
                    raise ServiceError(
                        "message_in_progress",
                        "Ответ готовится.",
                        details={"retry_after_seconds": 1},
                    )
            if chat.status != "active":
                raise ServiceError("chat_archived", "Чат в архиве.")
            if chat.generating:
                raise ServiceError(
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
                    command.use_history,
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

    replay, ticket, resolved = await run_sync(begin)
    if replay is not None:
        return replay

    def retrieve():
        allowed = {row.document_id: row for row in resolved.documents}
        history = []
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            spec = pinned_profile(uow, resolved, mode)
            if command.use_history and history_turns:
                candidates = uow.chats.history_candidates(uow, ctx, chat_id, ticket.seq)
                history = select_recent_history(candidates, allowed.keys())[:history_turns]
        query = normalized.question
        expanded = bool(history and should_expand_search(query))
        if expanded:
            query += " " + history[0][0].question
        result, meta = run_search(factory, user, providers, resolved, query, mode, spec, TOP_K)
        return result.chunks, history, expanded, allowed, query, meta

    def generate():
        with metrics.observe(metrics.retrieval):
            try:
                ranked, history, expanded, allowed, query, meta = retrieve()
            except ConflictError as exc:
                if exc.code == "context_changed":
                    raise ServiceError(
                        "context_changed", "Документы контекста изменились.", details=details
                    ) from exc
                raise
            except ServiceError as exc:
                if exc.code == "service_unavailable":
                    exc.details = details
                raise
            except (StorageUnavailable, OperationalError) as exc:
                raise ServiceError(
                    "service_unavailable", "Поиск недоступен.", details=details
                ) from exc
        if not ranked:
            searched = history_dependencies(history, (), used_for_search=expanded)
            return GenerationOutput(
                "insufficient_info",
                "Недостаточно информации.",
                tuple(allowed[did] for did in sorted(searched)),
                (),
                meta,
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
        with metrics.observe(metrics.generation):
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
        if not citations and result.supported == "full":
            metrics.increment(metrics.inconsistent)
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
                meta["retriever"],
                chunks_by_id[row.chunk_id].score,
            )
            for row in citations
        )
        return GenerationOutput(
            "answered" if sources else "insufficient_info",
            result.answer if sources else "Недостаточно информации.",
            tuple(allowed[did] for did in sorted(context)),
            sources,
            meta,
        )

    details = {"assistant_message_id": str(ticket.assistant_message_id)}

    def model_error(code):
        return ServiceError(code, "Модель недоступна.", details=details)

    def finish(output=None, error=None):
        with factory.begin(user) as uow:
            ctx = require_workspace(uow, user, workspace_id)
            if error is not None:
                outcome = uow.chats.fail_generation(uow, ctx, ticket, error)
            else:
                outcome = uow.chats.complete_generation(uow, ctx, ticket, output)
            uow.commit()
        if outcome == CompleteOutcome.CONTEXT_CHANGED:
            raise ServiceError(
                "context_changed", "Документы контекста изменились.", details=details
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
                return package(uow, ctx, exchange, outcome == CompleteOutcome.STALE)
            if message.generation_status == "pending":
                raise ServiceError(
                    "message_in_progress",
                    "Ответ готовится.",
                    details={"retry_after_seconds": 1},
                )
            if message.error_code in ("llm_unavailable", "llm_timeout"):
                raise model_error(message.error_code)
            raise ServiceError(
                "service_unavailable",
                "Генерация прервана. Повтори запрос с тем же client_message_id.",
                details=details,
            )

    try:
        async with semaphore.slot(user):
            output = await run_sync(generate)
            if check_session is not None:
                await check_session()
    except LLMUnavailable as exc:
        code = "llm_timeout" if isinstance(exc, LLMTimeout) else "llm_unavailable"
        result = await run_sync(finish, None, code)
        if result is None:
            raise model_error(code) from exc
    except Exception as exc:
        code = (
            "context_changed"
            if isinstance(exc, ServiceError) and exc.code == "context_changed"
            else "generation_interrupted"
            if isinstance(exc, ServiceError) and exc.code == "too_many_requests"
            else "internal_error"
        )
        result = await run_sync(finish, None, code)
        if result is None:
            raise
    else:
        result = await run_sync(finish, output)
    return result

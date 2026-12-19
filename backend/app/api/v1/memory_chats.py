"""Alpha chat application flow over disposable in-process state."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field, StrictBool

from app.api.alpha_http import ApiError
from app.api.v1.auth import Input, TextValue
from app.api.v1.chat_models import ChatCreate, ChatPatch
from app.api.v1.cursors import CursorBinding
from app.api.v1.memory_documents import MemoryDocuments, page
from app.auth.alpha import now, timestamp
from app.chat.alpha_requests import (
    Scope,
    ScopeInputError,
    history_dependencies,
    normalize_question,
    should_expand_search,
)
from app.chat.alpha_sources import build_alpha_sources
from app.domain.retrieval import RetrievedChunk
from app.llm.errors import LLMTimeout, LLMUnavailable
from app.llm.generation import (
    AlphaAdapterBridge,
    AlphaLLMAdapter,
    ContextFragment,
    GenerationRequest,
    HistoryTurn,
    bounded_fragments,
)
from app.retrieval.lexical import rank_texts

type ChatStatus = Literal["active", "archived"]


class ScopeBody(Input):
    type: Literal["workspace", "documents", "folders"]
    document_ids: list[UUID] | None = Field(None, max_length=100)
    folder_ids: list[UUID] | None = None
    include_subfolders: StrictBool | None = None


class Question(Input):
    client_message_id: UUID
    question: TextValue
    scope: ScopeBody | None = None
    use_history: StrictBool


@dataclass(slots=True)
class Message:
    id: UUID
    seq: int
    payload: dict


@dataclass(slots=True)
class Exchange:
    user: Message
    assistant: Message
    fingerprint: bytes
    context: set[UUID] = field(default_factory=set)
    hidden: bool = False
    removed_sources: set[str] = field(default_factory=set)


@dataclass(slots=True)
class Chat:
    workspace: UUID
    owner: UUID
    title: str
    title_source: str
    id: UUID = field(default_factory=uuid4)
    status: ChatStatus = "active"
    created: datetime = field(default_factory=now)
    updated: datetime = field(default_factory=now)
    last: datetime | None = None
    version: int = 1
    exchanges: dict[UUID, Exchange] = field(default_factory=dict)

    def generating(self) -> bool:
        return any(
            row.assistant.payload["generation_status"] == "pending"
            for row in self.exchanges.values()
        )

    def view(self):
        return {
            "id": self.id,
            "workspace_id": self.workspace,
            "title": self.title,
            "title_source": self.title_source,
            "status": self.status,
            "generating": self.generating(),
            "created_at": timestamp(self.created),
            "updated_at": timestamp(self.updated),
            "last_message_at": timestamp(self.last) if self.last else None,
            "version": self.version,
        }


class MemoryChats:
    def __init__(self, documents: MemoryDocuments, llm, *, history_turns: int = 2):
        self.documents = documents
        self.history_turns = history_turns
        self.llm: AlphaLLMAdapter = AlphaAdapterBridge(llm)
        self.chats: dict[UUID, Chat] = {}
        self.semaphore = asyncio.Semaphore(1)

    def get(self, request: Request, workspace_id: UUID, chat_id: UUID) -> Chat:
        user = request.state.session.user_id
        self.documents.access(user, workspace_id)
        chat = self.chats.get(chat_id)
        if chat is None or chat.workspace != workspace_id or chat.owner != user:
            raise ApiError(404, "chat_not_found", "Чат не найден.")
        return chat

    def redacted(self, row: Exchange) -> bool:
        return row.hidden or bool(row.context - self.documents.documents.keys())

    def assistant(self, row: Exchange) -> dict:
        content = row.assistant.payload
        if self.redacted(row):
            return content | {"redacted": True, "content": "", "sources": []}
        return content

    def delete_document_context(self, document_id: UUID) -> None:
        for chat in self.chats.values():
            for row in chat.exchanges.values():
                if document_id in row.context:
                    row.hidden = True
                    row.removed_sources.update(
                        item["id"] for item in row.assistant.payload["sources"]
                    )
                    row.assistant.payload.update(content="", sources=[])

    def resolve_scope(self, chat: Chat, scope: Scope):
        documents = {row.id: row for row in self.documents.items(chat.workspace)}
        if scope.type == "workspace":
            ready = [row for row in documents.values() if row.status == "ready"]
            if not ready:
                raise ApiError(409, "no_ready_documents", "Нет готовых документов.")
            return ready
        missing = [str(value) for value in scope.document_ids if value not in documents]
        if missing:
            raise ApiError(
                422,
                "scope_invalid",
                "Документы недоступны.",
                details={"invalid_document_ids": missing},
            )
        not_ready = [
            str(value) for value in scope.document_ids if documents[value].status != "ready"
        ]
        if not_ready:
            raise ApiError(
                409,
                "document_not_ready",
                "Документы ещё обрабатываются.",
                details={"document_ids": not_ready},
            )
        return [documents[value] for value in scope.document_ids]

    @staticmethod
    def retrieve(documents, question):
        chunks = sorted(
            ((document, chunk) for document in documents for chunk in document.result.chunks),
            key=lambda item: (item[0].id, item[1].position),
        )
        matches = rank_texts(
            question,
            (chunk.content for _, chunk in chunks),
            kinds=(doc.result.blocks[chunk.block_position].anchor.kind for doc, chunk in chunks),
            pages=(doc.result.blocks[chunk.block_position].anchor.page for doc, chunk in chunks),
            positions=(chunk.position for _, chunk in chunks),
            single_document=len(documents) == 1,
        )
        return tuple(
            ContextFragment(
                f"F{rank}",
                RetrievedChunk(
                    uuid5(doc.run, f"chunk:{chunk.position}"),
                    uuid5(doc.run, f"block:{chunk.block_position}"),
                    doc.id,
                    doc.run,
                    chunk.position,
                    chunk.content,
                    chunk.start_char,
                    chunk.end_char,
                    doc.result.blocks[chunk.block_position].anchor,
                    match.coverage,
                    rank,
                    "lexical",
                ),
                doc.name,
            )
            for rank, match in enumerate(matches, start=1)
            for doc, chunk in (chunks[match.index],)
        )

    async def ask(self, chat: Chat, body: Question):
        payload = body.scope
        if payload is not None and (
            payload.type == "folders"
            or payload.model_fields_set & {"folder_ids", "include_subfolders"}
            or (payload.type == "workspace" and "document_ids" in payload.model_fields_set)
        ):
            raise ApiError(422, "validation_error", "Недопустимая область поиска.")
        scope = Scope(payload.type, tuple(payload.document_ids or ())) if payload else None
        try:
            request = normalize_question(body.question, scope, body.use_history)
        except ScopeInputError as exc:
            raise ApiError(
                422,
                exc.code,
                str(exc),
                details={"max_length": 2000} if exc.code == "question_too_long" else None,
            ) from exc

        key = body.client_message_id
        row = chat.exchanges.get(key)
        fingerprint = request.fingerprint()
        if row is not None:
            if row.fingerprint != fingerprint:
                raise ApiError(422, "idempotency_mismatch", "Параметры повтора изменились.")
            status = row.assistant.payload["generation_status"]
            if status == "completed":
                return 200, row
            if status == "pending":
                raise ApiError(
                    409,
                    "message_in_progress",
                    "Ответ готовится.",
                    details={"retry_after_seconds": 1},
                )
        if chat.status != "active":
            raise ApiError(409, "chat_archived", "Чат в архиве.")
        if chat.generating():
            raise ApiError(
                409,
                "chat_busy",
                "Чат уже готовит ответ.",
                details={"retry_after_seconds": 1},
            )

        documents = self.resolve_scope(chat, request.scope)
        is_new = row is None
        if is_new:
            seq = 2 * len(chat.exchanges) + 1
            user_id, assistant_id = uuid4(), uuid4()
            created = timestamp(now())
            row = Exchange(
                Message(
                    user_id,
                    seq,
                    {
                        "id": user_id,
                        "seq": seq,
                        "role": "user",
                        "client_message_id": key,
                        "content": request.question,
                        "scope": request.scope.json_value(),
                        "use_history": body.use_history,
                        "created_at": created,
                    },
                ),
                Message(
                    assistant_id,
                    seq + 1,
                    {
                        "id": assistant_id,
                        "seq": seq + 1,
                        "role": "assistant",
                        "reply_to_id": user_id,
                        "generation_status": "pending",
                        "status": None,
                        "content": "",
                        "redacted": False,
                        "error": None,
                        "sources": [],
                        "created_at": created,
                        "updated_at": created,
                    },
                ),
                fingerprint,
            )
            chat.exchanges[key] = row
        else:
            row.assistant.payload.update(generation_status="pending", error=None)

        if chat.title_source == "default":
            start = request.question[:60]
            if len(request.question) > 60 and not request.question[60].isspace():
                start = start.rsplit(maxsplit=1)[0] if " " in start else start
            chat.title, chat.title_source = start.rstrip(), "auto"
        chat.updated = now()
        if is_new:
            chat.last = chat.updated
        chat.version += 1
        allowed = {doc.id for doc in documents}
        history = []
        query = request.question
        budget = 1500
        if body.use_history and self.history_turns:
            for previous in reversed(tuple(chat.exchanges.values())):
                answer = previous.assistant.payload
                if (
                    previous.user.seq >= row.user.seq
                    or answer["status"] != "answered"
                    or self.redacted(previous)
                    or not previous.context <= allowed
                ):
                    continue
                prior = previous.user.payload["content"]
                size = len(prior) + len(answer["content"])
                if size <= budget:
                    history.append((HistoryTurn(prior, answer["content"]), previous.context))
                    budget -= size
                    if len(history) == self.history_turns:
                        break
        expanded = bool(history and should_expand_search(query))
        if expanded:
            query += " " + history[0][0].question

        assistant = row.assistant.payload
        sources = ()
        answer = "В выбранных документах недостаточно информации."
        try:
            fragments = await asyncio.to_thread(self.retrieve, documents, query)
            context = history_dependencies(history, (), used_for_search=expanded)
            if fragments:
                prompt = GenerationRequest(
                    request.question,
                    bounded_fragments(fragments, query),
                    tuple(turn for turn, _ in reversed(history)),
                )
                prompt = self.llm.prepare_generation(prompt)
                context.update(fragment.chunk.document_id for fragment in prompt.fragments)
                if prompt.fragments:
                    context.update(
                        history_dependencies(history, prompt.history, used_for_search=False)
                    )
                async with self.semaphore:
                    result = await asyncio.to_thread(self.llm.generate_prepared, prompt)
                sources = build_alpha_sources(
                    prompt,
                    result,
                    {doc.run: doc.result.extracted_text for doc in documents},
                    {doc.id: doc.name for doc in documents},
                )
                if sources:
                    answer = result.answer
            if chat.id not in self.chats or context - self.documents.documents.keys():
                raise ApiError(
                    409,
                    "context_changed",
                    "Документы контекста изменились.",
                    details={"assistant_message_id": str(row.assistant.id)},
                )
        except (ApiError, LLMUnavailable, asyncio.CancelledError) as exc:
            if isinstance(exc, ApiError):
                error = exc
            elif isinstance(exc, asyncio.CancelledError):
                error = ApiError(503, "generation_interrupted", "Генерация прервана.")
            elif isinstance(exc, LLMTimeout):
                error = ApiError(
                    504,
                    "llm_timeout",
                    "Истекло время генерации.",
                    details={"assistant_message_id": str(row.assistant.id)},
                )
            else:
                error = ApiError(
                    503,
                    "llm_unavailable",
                    "Модель недоступна.",
                    details={"assistant_message_id": str(row.assistant.id)},
                )
            assistant.update(
                generation_status="failed",
                status=None,
                content="",
                sources=[],
                error={"code": error.code, "message": error.message},
                updated_at=timestamp(now()),
            )
            chat.updated = now()
            chat.version += 1
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise error from exc if error is not exc else None
        except Exception:
            assistant.update(
                generation_status="failed",
                error={"code": "generation_interrupted", "message": "Генерация прервана."},
                updated_at=timestamp(now()),
            )
            chat.updated = now()
            chat.version += 1
            raise

        row.context = context
        assistant.update(
            generation_status="completed",
            status="answered" if sources else "insufficient_info",
            content=answer,
            redacted=False,
            error=None,
            sources=[item.model_dump(mode="json") for item in sources],
            updated_at=timestamp(now()),
        )
        chat.last = chat.updated = now()
        chat.version += 1
        return 201, row


def build_chat_routes(service: MemoryChats) -> APIRouter:
    router = APIRouter()
    base = "/workspaces/{workspace_id}/chats"
    path = base + "/{chat_id}"

    def title(value):
        if value is None or not value.strip():
            raise ApiError(422, "validation_error", "Укажи заголовок чата.")
        return value.strip()

    @router.get(base, operation_id="listChats")
    async def list_chats(
        request: Request,
        workspace_id: UUID,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
        status: ChatStatus = "active",
        q: Annotated[TextValue | None, Query(min_length=1, max_length=100)] = None,
    ):
        owner = request.state.session.user_id
        service.documents.access(owner, workspace_id)
        term = q.casefold() if q else ""
        rows, next_cursor = page(
            [
                row
                for row in service.chats.values()
                if row.workspace == workspace_id
                and row.owner == owner
                and row.status == status
                and term in row.title.casefold()
            ],
            key=lambda row: row.last or row.created,
            limit=limit,
            cursor=cursor,
            binding=CursorBinding("listChats", workspace_id, repr((status, term)), "last", "desc"),
            secret=service.documents.secret,
        )
        return {"items": [row.view() for row in rows], "next_cursor": next_cursor}

    @router.post(base, operation_id="createChat", status_code=201)
    async def create(request: Request, workspace_id: UUID, body: ChatCreate):
        owner = request.state.session.user_id
        service.documents.access(owner, workspace_id)
        custom = "title" in body.model_fields_set
        chat = Chat(
            workspace_id,
            owner,
            title(body.title) if custom else "Новый чат",
            "user" if custom else "default",
        )
        service.chats[chat.id] = chat
        return chat.view()

    @router.get(path, operation_id="getChat")
    async def get(request: Request, workspace_id: UUID, chat_id: UUID):
        return service.get(request, workspace_id, chat_id).view()

    @router.patch(path, operation_id="updateChat")
    async def patch(request: Request, workspace_id: UUID, chat_id: UUID, body: ChatPatch):
        chat = service.get(request, workspace_id, chat_id)
        fields = body.model_fields_set
        if fields == {"version"} or ("status" in fields and body.status is None):
            raise ApiError(422, "validation_error", "Укажи изменения.")
        if body.version != chat.version:
            raise ApiError(
                409,
                "version_conflict",
                "Чат уже изменился.",
                details={"current_version": chat.version},
            )
        if "title" in fields:
            chat.title, chat.title_source = title(body.title), "user"
        if body.status is not None:
            chat.status = body.status
        chat.updated = now()
        chat.version += 1
        return chat.view()

    @router.delete(path, operation_id="deleteChat", status_code=204)
    async def delete(request: Request, workspace_id: UUID, chat_id: UUID):
        service.get(request, workspace_id, chat_id)
        del service.chats[chat_id]

    @router.get(path + "/messages", operation_id="listMessages")
    async def messages(
        request: Request,
        workspace_id: UUID,
        chat_id: UUID,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
    ):
        chat = service.get(request, workspace_id, chat_id)
        all_rows = []
        for row in chat.exchanges.values():
            all_rows.extend(
                (row.user, Message(row.assistant.id, row.assistant.seq, service.assistant(row)))
            )
        rows, next_cursor = page(
            all_rows,
            key=lambda row: row.seq,
            limit=limit,
            cursor=cursor,
            binding=CursorBinding("listMessages", workspace_id, str(chat_id), "seq", "desc"),
            secret=service.documents.secret,
        )
        return {"items": [row.payload for row in reversed(rows)], "next_cursor": next_cursor}

    @router.post(
        path + "/messages",
        operation_id="askQuestion",
        status_code=201,
        responses={200: {"description": "Сохранённый результат"}},
    )
    async def ask(
        request: Request, response: Response, workspace_id: UUID, chat_id: UUID, body: Question
    ):
        chat = service.get(request, workspace_id, chat_id)
        response.status_code, row = await service.ask(chat, body)
        return {
            "chat": chat.view(),
            "user_message": row.user.payload,
            "assistant_message": service.assistant(row),
        }

    @router.get(path + "/messages/{message_id}/sources/{source_id}", operation_id="getSource")
    async def source(
        request: Request, workspace_id: UUID, chat_id: UUID, message_id: UUID, source_id: UUID
    ):
        chat = service.get(request, workspace_id, chat_id)
        for row in chat.exchanges.values():
            if row.assistant.id != message_id:
                continue
            if service.redacted(row) and str(source_id) in row.removed_sources:
                raise ApiError(410, "source_unavailable", "Источник недоступен.")
            for item in row.assistant.payload["sources"]:
                if item["id"] == str(source_id):
                    document = service.documents.documents.get(UUID(item["document_id"]))
                    context = None
                    if document and document.result and str(document.run) == str(item["run_id"]):
                        blocks = document.result.blocks
                        for index, block in enumerate(blocks):
                            if str(uuid5(document.run, f"block:{block.position}")) == str(
                                item["block_id"]
                            ):
                                context = {
                                    "before": blocks[index - 1].content[-1500:] if index else "",
                                    "after": blocks[index + 1].content[:1500]
                                    if index + 1 < len(blocks)
                                    else "",
                                }
                                break
                    return item | {"context": context}
        raise ApiError(404, "source_not_found", "Источник не найден.")

    return router

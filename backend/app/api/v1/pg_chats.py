"""Private Alpha chats backed by A5 transaction boundaries."""

from dataclasses import asdict
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field, WithJsonSchema

from app import metrics
from app.api.alpha_http import ApiError
from app.api.v1.auth import Input, TextValue
from app.api.v1.chat_models import ChatCreate, ChatPatch
from app.api.v1.cursors import CursorBinding, decode_cursor, encode_cursor
from app.api.v1.pg_chat_inputs import Question, ScopeInput
from app.api.v1.postgres import workspace_route
from app.api.v1.responses import (
    ApiResponse,
    Chat,
    ChatPage,
    Location,
    MessageExchange,
    MessagePage,
    SourceDetail,
    errors,
)
from app.auth.alpha import now, timestamp
from app.chat.alpha_requests import Scope
from app.domain.chats import DocumentsScope, FoldersScope, WorkspaceScope
from app.domain.common import UNSET
from app.domain.gamma_contracts import Mode
from app.llm.generation import AlphaAdapterBridge, AlphaLLMAdapter
from app.retrieval.gamma import pinned_profile, retrieve
from app.services.chat_generation import AskCommand, GenerationLimit, ask_question
from app.services.workspace_access import require_workspace


class SearchRequest(Input):
    query: TextValue = Field(min_length=1, max_length=2000)
    scope: ScopeInput
    retriever: Mode
    top_k: int = Field(10, ge=1, le=50, strict=True)


class Hit(ApiResponse):
    rank: int = Field(ge=1)
    score: float
    document_id: UUID
    filename: str
    chunk_id: UUID
    run_id: UUID
    content: str
    location: Location


class SearchResult(ApiResponse):
    retriever: Mode
    degraded: bool
    embedding_model: Annotated[str | None, WithJsonSchema({"type": ["string", "null"]})]
    items: list[Hit] = Field(max_length=50)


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
        return payload | {
            "client_message_id": row.client_message_id,
            "scope": row.scope,
            "use_history": row.use_history,
        }
    if (
        row.generation_status == "completed"
        and not row.redacted
        and row.meta
        and (
            row.meta.get("retriever") in ("lexical", "fts", "vector", "hybrid")
            and isinstance(row.meta.get("degraded"), bool)
        )
    ):
        payload["meta"] = {key: row.meta[key] for key in ("retriever", "degraded")}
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


def title(value):
    if value is None or not value.strip():
        raise ApiError(422, "validation_error", "Укажи заголовок чата.")
    return value.strip()


def build_pg_chat_routes(
    factory,
    storage,
    llm,
    secret: bytes,
    concurrency: int = 1,
    history_turns: int = 2,
    *,
    providers=None,
    mode="lexical",
    diagnostics=False,
    guard=None,
) -> APIRouter:
    router = APIRouter(route_class=workspace_route(factory))
    base = "/workspaces/{workspace_id}/chats"
    path = base + "/{chat_id}"
    semaphore = GenerationLimit(concurrency)
    alpha_llm: AlphaLLMAdapter = AlphaAdapterBridge(llm)

    if diagnostics:

        @router.post(
            "/workspaces/{workspace_id}/search",
            operation_id="searchDiagnostics",
            response_model=SearchResult,
            responses=errors(401, 403, 404, 409, 422, 503),
        )
        def search(request: Request, workspace_id: UUID, body: SearchRequest):
            user = request.state.session.user_id
            choice = body.scope
            if choice.type == "documents":
                selected = DocumentsScope(tuple(choice.document_ids))
            elif choice.type == "folders":
                selected = FoldersScope(tuple(choice.folder_ids), choice.include_subfolders)
            else:
                selected = WorkspaceScope()
            query = body.query.strip()
            if not query:
                raise ApiError(422, "validation_error", "Пустой запрос.")
            with metrics.observe(metrics.retrieval):
                with factory.begin(user) as uow:
                    ctx = require_workspace(uow, user, workspace_id, action="search.diagnostics")
                    scope = uow.scope.resolve(uow, ctx, selected)
                    spec = pinned_profile(uow, scope, body.retriever)
                result, _ = retrieve(
                    factory,
                    user,
                    providers,
                    scope,
                    query,
                    body.retriever,
                    spec,
                    body.top_k,
                    diagnostics=True,
                )
            names = {d.document_id: d.filename for d in scope.documents}
            return {
                "retriever": result.retriever,
                "degraded": result.degraded,
                "embedding_model": spec.name.split("/")[-1] if result.embedding_model_id else None,
                "items": [
                    {
                        "rank": r.rank,
                        "score": r.score,
                        "document_id": r.document_id,
                        "filename": names[r.document_id],
                        "chunk_id": r.chunk_id,
                        "run_id": r.run_id,
                        "content": r.content,
                        "location": source_view(r)["location"],
                    }
                    for r in result.chunks
                ],
            }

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
        selection = body.scope
        if selection is None:
            scope = None
        elif selection.type == "folders":
            scope = Scope(
                "folders",
                folder_ids=tuple(selection.folder_ids),
                include_subfolders=selection.include_subfolders,
            )
        elif selection.type == "documents":
            scope = Scope("documents", tuple(selection.document_ids))
        else:
            scope = Scope("workspace")
        result = await ask_question(
            factory,
            storage,
            alpha_llm,
            semaphore,
            AskCommand(
                request.state.session.user_id,
                workspace_id,
                chat_id,
                body.client_message_id,
                body.question,
                scope,
                body.use_history,
            ),
            history_turns,
            mode=mode,
            providers=providers,
            check_session=(lambda: guard(request)) if guard else None,
        )
        response.status_code = 200 if result.replayed else 201
        return {
            "chat": chat_view(result.chat),
            "user_message": message_view(result.exchange.user_message),
            "assistant_message": message_view(result.exchange.assistant_message),
        }

    return router

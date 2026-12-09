from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Literal, Protocol
from uuid import UUID

from app.domain.common import UNSET, AccessContext, CursorKey, Page, Unset
from app.domain.exceptions import StorageLayerError
from app.domain.processing import Anchor, DocumentFormat

RetrieverKind = Literal["lexical", "fts", "vector", "hybrid"]
AnswerStatus = Literal["answered", "partial", "insufficient_info"]
GenerationStatus = Literal["pending", "completed", "failed"]


@dataclass(frozen=True)
class WorkspaceScope:
    type: Literal["workspace"] = "workspace"


@dataclass(frozen=True)
class FoldersScope:
    folder_ids: tuple[UUID, ...]
    include_subfolders: bool = True
    type: Literal["folders"] = "folders"


@dataclass(frozen=True)
class DocumentsScope:
    document_ids: tuple[UUID, ...]
    type: Literal["documents"] = "documents"


Scope = WorkspaceScope | FoldersScope | DocumentsScope


@dataclass(frozen=True)
class ScopeDocument:
    document_id: UUID
    run_id: UUID
    filename: str
    format: DocumentFormat


@dataclass(frozen=True)
class ResolvedScope:
    workspace_id: UUID
    normalized: Scope
    documents: tuple[ScopeDocument, ...]
    embedding_model_id: int | None
    resolved_at: datetime


class ScopeError(StorageLayerError):
    def __init__(self, code: str, ids: tuple[UUID, ...] = (), message: str = "") -> None:
        self.ids = ids
        super().__init__(code, message or code)


class ScopeResolver(Protocol):
    def resolve(self, uow: Any, ctx: AccessContext, scope: Scope) -> ResolvedScope: ...


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: UUID
    block_id: UUID
    document_id: UUID
    run_id: UUID
    position: int
    content: str
    start_char: int
    end_char: int
    anchor: Anchor
    score: float
    rank: int
    retriever: RetrieverKind


@dataclass(frozen=True)
class RetrievalResult:
    retriever: RetrieverKind
    chunks: tuple[RetrievedChunk, ...]
    degraded: bool
    embedding_model_id: int | None
    latency_ms: int


class Retriever(Protocol):
    def search(
        self, uow: Any, ctx: AccessContext, query: str, scope: ResolvedScope, top_k: int
    ) -> RetrievalResult: ...


@dataclass(frozen=True)
class NewSource:
    id: UUID
    document_id: UUID
    run_id: UUID
    block_id: UUID
    chunk_id: UUID
    filename_snapshot: str
    format: DocumentFormat
    quote: str
    start_char: int
    end_char: int
    anchor: Anchor
    retriever: RetrieverKind
    score: float | None = None


@dataclass(frozen=True)
class SourceView:
    id: UUID
    document_id: UUID
    filename: str
    format: DocumentFormat
    run_id: UUID
    block_id: UUID
    chunk_id: UUID
    start_char: int
    end_char: int
    quote: str
    anchor: Anchor
    availability: Literal["available", "reprocessed"]


@dataclass(frozen=True)
class ChatRecord:
    id: UUID
    workspace_id: UUID
    owner_id: UUID
    title: str
    title_source: Literal["default", "auto", "user"]
    status: Literal["active", "archived"]
    generating: bool
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None
    version: int


@dataclass(frozen=True)
class MessageView:
    id: UUID
    seq: int
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime
    updated_at: datetime
    scope: Mapping[str, Any] | None = None
    client_message_id: UUID | None = None
    use_history: bool | None = None
    reply_to_id: UUID | None = None
    generation_status: GenerationStatus | None = None
    answer_status: AnswerStatus | None = None
    redacted: bool = False
    error_code: str | None = None
    sources: tuple[SourceView, ...] = ()


@dataclass(frozen=True)
class StoredExchange:
    user_message: MessageView
    assistant_message: MessageView
    request_fingerprint: bytes


@dataclass(frozen=True)
class HistoryPair:
    question: str
    answer: str
    context_document_ids: tuple[UUID, ...]


@dataclass(frozen=True)
class GenerationTicket:
    user_message_id: UUID
    assistant_message_id: UUID
    seq: int
    attempt: UUID
    is_retry: bool


@dataclass(frozen=True)
class GenerationOutput:
    answer_status: AnswerStatus
    content: str
    context: tuple[ScopeDocument, ...]
    sources: tuple[NewSource, ...]
    meta: Mapping[str, Any]


class CompleteOutcome(Enum):
    STORED = "stored"
    STALE = "stale"
    CONTEXT_CHANGED = "context_changed"


class ChatRepository(Protocol):
    def create_chat(
        self,
        uow: Any,
        ctx: AccessContext,
        *,
        chat_id: UUID,
        title: str = "Новый чат",
        title_source: Literal["default", "user"] = "default",
    ) -> ChatRecord: ...
    def get_chat(self, uow: Any, ctx: AccessContext, chat_id: UUID) -> ChatRecord: ...
    def list_chats(
        self,
        uow: Any,
        ctx: AccessContext,
        *,
        q: str | None = None,
        status: Literal["active", "archived"] | None = None,
        limit: int = 50,
        after: CursorKey | None = None,
    ) -> Page[ChatRecord]: ...
    def update_chat(
        self,
        uow: Any,
        ctx: AccessContext,
        chat_id: UUID,
        version: int,
        *,
        title: str | Unset = UNSET,
        status: Literal["active", "archived"] | Unset = UNSET,
    ) -> ChatRecord: ...
    def delete_chat(self, uow: Any, ctx: AccessContext, chat_id: UUID) -> None: ...
    def find_by_client_id(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, client_message_id: UUID
    ) -> StoredExchange | None: ...
    def begin_generation(
        self,
        uow: Any,
        ctx: AccessContext,
        chat_id: UUID,
        client_message_id: UUID,
        question: str,
        scope: Scope,
        use_history: bool,
        fingerprint: bytes,
    ) -> GenerationTicket: ...
    def retry_generation(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, client_message_id: UUID
    ) -> GenerationTicket: ...
    def history_candidates(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, before_seq: int, limit: int = 2
    ) -> tuple[HistoryPair, ...]: ...
    def complete_generation(
        self, uow: Any, ctx: AccessContext, ticket: GenerationTicket, output: GenerationOutput
    ) -> CompleteOutcome: ...
    def fail_generation(
        self, uow: Any, ctx: AccessContext, ticket: GenerationTicket, error_code: str
    ) -> CompleteOutcome: ...
    def list_messages(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, limit: int, before: CursorKey | None
    ) -> Page[MessageView]: ...
    def get_source(
        self, uow: Any, ctx: AccessContext, chat_id: UUID, message_id: UUID, source_id: UUID
    ) -> SourceView: ...

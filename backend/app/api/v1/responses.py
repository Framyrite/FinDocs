"""Response models for the PostgreSQL Alpha endpoints."""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.api.v1.cursors import MAX_TOKEN_LENGTH
from app.api.v1.pg_chat_inputs import ScopeInput
from app.chat.alpha_sources import TxtLocation

Timestamp = Annotated[str, WithJsonSchema({"type": "string", "format": "date-time"})]
Email = Annotated[str, WithJsonSchema({"type": "string", "format": "email", "maxLength": 254})]
Version = Annotated[int, Field(ge=1)]
Positive = Annotated[int, Field(ge=1)]
Count = Annotated[int, Field(ge=0)]
NullableText = Annotated[str | None, WithJsonSchema({"type": ["string", "null"]})]
NullableCount = Annotated[Count | None, WithJsonSchema({"type": ["integer", "null"], "minimum": 0})]
NullablePositive = Annotated[
    Positive | None, WithJsonSchema({"type": ["integer", "null"], "minimum": 1})
]
Cursor = Annotated[
    Annotated[str, Field(max_length=MAX_TOKEN_LENGTH)] | None,
    WithJsonSchema({"type": ["string", "null"], "maxLength": MAX_TOKEN_LENGTH}),
]
UserAgent = Annotated[
    Annotated[str, Field(max_length=256)] | None,
    WithJsonSchema({"type": ["string", "null"], "maxLength": 256}),
]
RecoveryCode = Annotated[str, Field(pattern=r"^[A-Z2-9]{4}(-[A-Z2-9]{4}){4}$")]
DocumentFormat = Literal["txt", "pdf", "docx"]


class ApiResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorBody(ApiResponse):
    code: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    request_id: Annotated[str, Field(max_length=64)]


class ErrorResponse(ApiResponse):
    error: ErrorBody


def errors(*statuses: int) -> dict[int, dict]:
    responses = {status: {"model": ErrorResponse} for status in statuses}
    if 429 in responses:
        responses[429]["headers"] = {"Retry-After": {"schema": {"type": "integer", "minimum": 1}}}
    if 416 in responses:
        responses[416]["headers"] = {"Content-Range": {"schema": {"type": "string"}}}
    return responses


class User(ApiResponse):
    id: UUID
    email: Email
    display_name: str
    created_at: Timestamp


class AuthResponse(ApiResponse):
    user: User
    personal_workspace_id: UUID
    session_expires_at: Timestamp
    csrf_token: str


class RegisterResponse(AuthResponse):
    recovery_code: RecoveryCode


class RecoveryCodeResponse(ApiResponse):
    recovery_code: RecoveryCode


class Session(ApiResponse):
    id: UUID
    current: bool
    created_at: Timestamp
    last_seen_at: Timestamp
    expires_at: Timestamp
    user_agent: UserAgent


class SessionList(ApiResponse):
    items: Annotated[list[Session], Field(max_length=50)]


class WorkspaceUsage(ApiResponse):
    document_count: Count
    document_limit: Positive
    storage_bytes: Count
    storage_limit_bytes: Positive


class Workspace(ApiResponse):
    id: UUID
    name: Annotated[str, Field(min_length=1, max_length=100)]
    kind: Literal["personal", "shared"]
    status: Literal["active", "archived", "pending_deletion"]
    my_role: Literal["owner", "editor", "viewer"]
    member_count: Positive
    usage: WorkspaceUsage
    created_at: Timestamp
    updated_at: Timestamp
    archived_at: Timestamp | None
    delete_after: Timestamp | None
    version: Version


class WorkspaceList(ApiResponse):
    items: list[Workspace]


class Folder(ApiResponse):
    id: UUID
    workspace_id: UUID
    parent_id: UUID | None
    name: Annotated[str, Field(min_length=1, max_length=100)]
    depth: Annotated[int, Field(ge=1, le=3)]
    document_count: Count
    created_at: Timestamp
    updated_at: Timestamp
    version: Version


class FolderList(ApiResponse):
    items: Annotated[list[Folder], Field(max_length=1000)]


class UserRef(ApiResponse):
    id: UUID
    display_name: str
    deleted: bool


class Member(ApiResponse):
    user: UserRef
    email: Email
    role: Literal["owner", "editor", "viewer"]
    joined_at: Timestamp


class MemberList(ApiResponse):
    items: Annotated[list[Member], Field(max_length=200)]


class Invitation(ApiResponse):
    id: UUID
    role: Literal["editor", "viewer"]
    status: Literal["pending", "accepted", "revoked", "expired"]
    invited_by: UserRef | None
    created_at: Timestamp
    expires_at: Timestamp


class InvitationCreated(Invitation):
    invite_url: str


class InvitationList(ApiResponse):
    items: Annotated[list[Invitation], Field(max_length=50)]


class InvitationPreview(ApiResponse):
    workspace_name: str
    role: Literal["editor", "viewer"]
    expires_at: Timestamp


class UnreadablePages(ApiResponse):
    code: Literal["pages_without_text"]
    pages: Annotated[list[Positive], Field(max_length=1000)]


class DocumentWarning(ApiResponse):
    code: Literal["content_truncated", "unsupported_elements_skipped"]


class DocumentOperation(ApiResponse):
    kind: Literal["reprocess"]
    state: Literal["queued", "running", "failed"]
    error_code: NullableText
    error_message: NullableText


class Document(ApiResponse):
    id: UUID
    workspace_id: UUID
    folder_id: UUID | None
    filename: Annotated[str, Field(min_length=1, max_length=255)]
    format: DocumentFormat
    status: Literal["uploaded", "processing", "ready", "error"]
    error_code: NullableText
    error_message: NullableText
    operation: DocumentOperation | None
    warnings: list[UnreadablePages | DocumentWarning]
    size_bytes: Positive
    page_count: NullableCount
    uploaded_by: UserRef
    can_delete: bool
    created_at: Timestamp
    updated_at: Timestamp
    version: Version


class DocumentPage(ApiResponse):
    items: list[Document]
    total: Count
    next_cursor: Cursor


class Chat(ApiResponse):
    id: UUID
    workspace_id: UUID
    title: Annotated[str, Field(min_length=1, max_length=120)]
    title_source: Literal["default", "auto", "user"]
    status: Literal["active", "archived"]
    generating: bool
    created_at: Timestamp
    updated_at: Timestamp
    last_message_at: Timestamp | None
    version: Version


class ChatPage(ApiResponse):
    items: list[Chat]
    next_cursor: Cursor


class TableRef(ApiResponse):
    table: Positive
    row: Positive


NullableTableRef = Annotated[
    TableRef | None,
    WithJsonSchema(TableRef.model_json_schema() | {"type": ["object", "null"]}),
]


class PdfLocation(ApiResponse):
    kind: Literal["pdf"]
    page: Positive
    table: NullableTableRef


class DocxLocation(ApiResponse):
    kind: Literal["docx"]
    paragraph: NullablePositive
    section: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=9)]
    table: NullableTableRef


Location = Annotated[TxtLocation | PdfLocation | DocxLocation, Field(discriminator="kind")]


class PreviewHeading(ApiResponse):
    block_id: UUID
    title: Annotated[str, Field(max_length=200)]
    level: Annotated[int, Field(ge=1, le=9)]
    location: Location


class PreviewInfo(ApiResponse):
    document_id: UUID
    format: Literal["txt", "pdf", "docx"]
    run_id: UUID
    run_status: Literal["active", "superseded"]
    modes: Annotated[list[Literal["pdf_original", "text"]], Field(min_length=1)]
    page_count: NullablePositive
    block_count: Positive
    outline: Annotated[list[PreviewHeading], Field(max_length=500)]


class PreviewBlock(ApiResponse):
    block_id: UUID
    position: Annotated[int, Field(ge=0)]
    block_type: Literal["text", "paragraph", "heading", "list_item", "table_row"]
    text: str
    start_char: Annotated[int, Field(ge=0)]
    end_char: Positive
    location: Location


class PreviewBlockPage(ApiResponse):
    run_id: UUID
    items: Annotated[list[PreviewBlock], Field(max_length=100)]
    next_cursor: Cursor


class Source(ApiResponse):
    id: UUID
    document_id: UUID
    filename: str
    format: DocumentFormat
    run_id: UUID
    block_id: UUID
    chunk_id: UUID
    start_char: Count
    end_char: Positive
    quote: str
    location: Location
    location_label: str
    availability: Literal["available", "reprocessed"]


class SourceContext(ApiResponse):
    before: Annotated[str, Field(max_length=1500)]
    after: Annotated[str, Field(max_length=1500)]


class SourceDetail(Source):
    context: SourceContext | None


class UserMessage(ApiResponse):
    id: UUID
    client_message_id: UUID
    seq: Positive
    role: Literal["user"]
    content: str
    scope: ScopeInput
    use_history: bool
    created_at: Timestamp


class GenerationError(ApiResponse):
    code: Literal[
        "llm_unavailable",
        "llm_timeout",
        "generation_interrupted",
        "context_changed",
        "internal_error",
    ]
    message: str


class RetrievalMeta(ApiResponse):
    retriever: Literal["lexical", "fts", "vector", "hybrid"]
    degraded: bool

    @model_validator(mode="after")
    def check_fallback(self):
        if self.degraded and self.retriever != "fts":
            raise ValueError("degraded retrieval requires FTS")
        return self


class AssistantMessage(ApiResponse):
    id: UUID
    seq: Annotated[int, Field(ge=2)]
    role: Literal["assistant"]
    reply_to_id: UUID
    generation_status: Literal["pending", "completed", "failed"]
    status: Literal["answered", "partial", "insufficient_info"] | None
    content: str
    redacted: bool
    error: GenerationError | None
    sources: Annotated[list[Source], Field(max_length=10)]
    created_at: Timestamp
    updated_at: Timestamp

    meta: RetrievalMeta | SkipJsonSchema[None] = Field(
        default_factory=lambda: None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_retrieval(self):
        if "meta" in self.model_fields_set and (
            self.meta is None or self.redacted or self.generation_status != "completed"
        ):
            raise ValueError("meta requires a completed, visible answer")
        if (
            self.status == "partial"
            and not self.redacted
            and (self.generation_status != "completed" or not self.sources)
        ):
            raise ValueError("partial answer requires verified sources")
        return self


class MessagePage(ApiResponse):
    items: list[Annotated[UserMessage | AssistantMessage, Field(discriminator="role")]]
    next_cursor: Cursor


class MessageExchange(ApiResponse):
    user_message: UserMessage
    assistant_message: AssistantMessage
    chat: Chat

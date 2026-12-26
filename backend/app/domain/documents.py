from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import UUID

from app.domain.blobs import BlobInfo
from app.domain.common import UNSET, AccessContext, CursorKey, DocumentStatus, Page, Unset, UserRef
from app.domain.jobs import JobLease

if TYPE_CHECKING:
    from app.domain.chats import ResolvedScope, RetrievedChunk
    from app.domain.embeddings import PublishGuard
from app.domain.processing import DocumentFormat, DocumentWarning, ProcessingResult


@dataclass(frozen=True)
class NewDocument:
    id: UUID
    workspace_id: UUID
    folder_id: UUID | None
    uploaded_by: UUID
    filename: str
    format: DocumentFormat
    blob: BlobInfo


@dataclass(frozen=True)
class DocumentQuery:
    q: str | None = None
    status: DocumentStatus | None = None
    format: DocumentFormat | None = None
    folder: UUID | Literal["root"] | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    sort: Literal["created_at", "filename", "size_bytes"] = "created_at"
    order: Literal["asc", "desc"] = "desc"
    limit: int = 50
    after: CursorKey | None = None


@dataclass(frozen=True)
class DocumentRecord:
    id: UUID
    workspace_id: UUID
    folder_id: UUID | None
    filename: str
    format: DocumentFormat
    size_bytes: int
    sha256: bytes
    storage_key: str
    status: DocumentStatus
    error_code: str | None
    reprocess_state: Literal["queued", "running", "failed"] | None
    reprocess_error_code: str | None
    warnings: tuple[DocumentWarning, ...]
    page_count: int | None
    active_run_id: UUID | None
    uploaded_by: UserRef
    created_at: datetime
    updated_at: datetime
    version: int


@dataclass(frozen=True)
class DocumentLimits:
    max_documents: int
    max_storage_bytes: int


class DocumentRepository(Protocol):
    def create(
        self, ctx: AccessContext, doc: NewDocument, limits: DocumentLimits
    ) -> DocumentRecord: ...
    def get(self, ctx: AccessContext, document_id: UUID) -> DocumentRecord: ...
    def list(self, ctx: AccessContext, query: DocumentQuery) -> Page[DocumentRecord]: ...
    def update(
        self,
        ctx: AccessContext,
        document_id: UUID,
        version: int,
        *,
        filename: str | Unset = UNSET,
        folder_id: UUID | None | Unset = UNSET,
    ) -> DocumentRecord: ...
    def soft_delete(self, ctx: AccessContext, document_id: UUID) -> None: ...


@dataclass(frozen=True)
class ProcessingRunResult:
    run_id: UUID
    result: ProcessingResult
    extracted_text_blob: BlobInfo
    embeddings: Mapping[int, Sequence[Sequence[float]]]
    stats: Mapping[str, int | float]


class PublishOutcome(Enum):
    PUBLISHED = "published"
    DOCUMENT_GONE = "document_gone"


class ProcessingRepository(Protocol):
    def publish_run(
        self,
        uow: Any,
        lease: JobLease,
        run: ProcessingRunResult,
        *,
        guard: PublishGuard | None = None,
    ) -> PublishOutcome: ...
    def mark_failed(self, uow: Any, lease: JobLease, error_code: str, retryable: bool) -> None: ...

    def chunks_for_scope(
        self, ctx: AccessContext, scope: ResolvedScope
    ) -> tuple[RetrievedChunk, ...]: ...

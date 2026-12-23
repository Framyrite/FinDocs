"""Gamma storage contracts. The caller owns the transaction."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from app.domain.chats import ResolvedScope
    from app.domain.common import AccessContext
    from app.domain.documents import ProcessingRunResult, PublishOutcome
    from app.domain.jobs import JobLease
    from app.domain.retrieval import RetrievedChunk
    from app.repositories.uow import UnitOfWork

Vector = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ModelSpec:
    model_id: int
    name: str
    revision: str
    digest: str
    dimensions: Literal[384, 768, 1024]
    provider: Literal["sentence_transformers", "ollama", "mock"]
    tokenizer_sha256: str
    preprocessing_version: str
    query_prefix: str
    passage_prefix: str
    pooling: str
    normalize: bool
    max_tokens: int
    max_batch: int
    timeout_ms: int
    distance: Literal["cosine"] = "cosine"


@dataclass(frozen=True, slots=True)
class Registry:
    epoch: int
    active: ModelSpec | None
    building: ModelSpec | None


@dataclass(frozen=True, slots=True)
class PublishGuard:
    epoch: int
    document_version: int
    previous_run_id: UUID | None


class RegistryChanged(Exception):
    """Rollback, reload registry, compute missing batches outside UoW."""


class EmbeddingRepository(Protocol):
    """Methods below are bound to the current UoW, never commit internally."""

    def profiles(self) -> Registry: ...
    def by_id(self, model_id: int) -> ModelSpec: ...
    def register(self, spec: ModelSpec) -> None: ...
    def start_build(self, model_id: int) -> None: ...
    def missing_count(self, model_id: int) -> int: ...
    def activate(self, model_id: int) -> None: ...
    def publish_run(
        self, uow: UnitOfWork, lease: JobLease, run: ProcessingRunResult, *, guard: PublishGuard
    ) -> PublishOutcome: ...
    def missing_chunks(
        self, lease: JobLease, model_id: int, run_id: UUID, limit: int
    ) -> tuple[RetrievedChunk, ...]: ...
    def write_backfill(
        self, lease: JobLease, model_id: int, run_id: UUID, rows: Mapping[UUID, Vector]
    ) -> int: ...
    def cleanup_retired(self, limit: int) -> int: ...
    def fts(
        self, ctx: AccessContext, scope: ResolvedScope, query: str, limit: int
    ) -> tuple[RetrievedChunk, ...]: ...
    def vector(
        self, ctx: AccessContext, scope: ResolvedScope, model_id: int, vector: Vector, limit: int
    ) -> tuple[RetrievedChunk, ...]: ...

    def cancel_build(self, model_id: int) -> None: ...

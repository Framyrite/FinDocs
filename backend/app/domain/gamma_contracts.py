"""Gamma v1 ports for M13 and the storage, monitoring and recovery adapters."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from app.domain.embeddings import (
    EmbeddingRepository,
    ModelSpec,
    PublishGuard,
    Registry,
    RegistryChanged,
    Vector,
)
from app.domain.monitoring import Monitoring, QueueStats
from app.domain.recovery import Checkpoint, Event, Pause, Recovery, Snapshot, StorageRef
from app.domain.retrieval import RetrievedChunk

if TYPE_CHECKING:
    from app.domain.chats import ResolvedScope
    from app.domain.common import AccessContext
    from app.repositories.uow import UnitOfWork

__all__ = [
    "Checkpoint",
    "EmbeddingError",
    "EmbeddingProvider",
    "EmbeddingRepository",
    "Event",
    "Failure",
    "Mode",
    "ModelSpec",
    "Monitoring",
    "Pause",
    "PreparedQuery",
    "PublishGuard",
    "QueueStats",
    "Recovery",
    "Registry",
    "RegistryChanged",
    "RetrievalResult",
    "RetrievedChunk",
    "Retriever",
    "Snapshot",
    "StorageRef",
    "Vector",
]

Mode = Literal["lexical", "fts", "vector", "hybrid"]
Failure = Literal[
    "timeout",
    "unavailable",
    "invalid_config",
    "input_too_long",
    "batch_too_large",
    "invalid_output",
    "empty_input",
]


class EmbeddingError(Exception):
    def __init__(self, code: Failure):
        super().__init__(code)
        self.code = code
        self.retryable = code in ("timeout", "unavailable")


class EmbeddingProvider(Protocol):
    @property
    def spec(self) -> ModelSpec: ...
    def embed_query(self, text: str) -> Vector: ...
    def embed_documents(self, texts: Sequence[str]) -> tuple[Vector, ...]: ...


@dataclass(frozen=True, slots=True)
class PreparedQuery:
    mode: Mode
    text: str
    scope: ResolvedScope
    model_id: int | None
    vector: Vector | None
    fallback: Literal["timeout", "unavailable", "input_too_long"] | None = None


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    retriever: Mode
    chunks: tuple[RetrievedChunk, ...]
    degraded: bool
    embedding_model_id: int | None
    latency_ms: int


class Retriever(Protocol):
    def search(
        self,
        uow: UnitOfWork,
        ctx: AccessContext,
        query: str,
        scope: ResolvedScope,
        top_k: int,
        *,
        prepared: PreparedQuery,
    ) -> RetrievalResult: ...

"""Run-scoped retrieval data shared by search and generation."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.domain.processing import Anchor


@dataclass(frozen=True, slots=True)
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
    retriever: Literal["lexical", "fts", "vector", "hybrid"]

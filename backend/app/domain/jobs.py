from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

JobKind = Literal["process_document", "embed_backfill", "purge_document", "purge_workspace"]


@dataclass(frozen=True)
class JobLease:
    job_id: UUID
    kind: JobKind
    lease_token: UUID
    attempt: int
    max_attempts: int
    lease_until: datetime
    workspace_id: UUID | None
    document_id: UUID | None
    payload: Mapping[str, Any]


class JobRepository(Protocol):
    def claim(self, worker_id: str, kinds: frozenset[JobKind]) -> JobLease | None: ...
    def heartbeat(self, lease: JobLease) -> bool: ...
    def reap_expired(self, limit: int = 100) -> int: ...
    def enqueue(
        self,
        uow: Any,
        kind: JobKind,
        dedup_key: str,
        *,
        workspace_id: UUID | None,
        document_id: UUID | None,
        payload: Mapping[str, Any] = {},
    ) -> UUID: ...

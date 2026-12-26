"""Gamma recovery ports. External journal IDs are decimal strings on the wire."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager as ContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Pause:
    owner: UUID
    fence: int
    until: datetime


@dataclass(frozen=True, slots=True)
class Snapshot:
    exported_id: str
    db_snapshot: str
    db_snapshot_at: datetime


@dataclass(frozen=True, slots=True)
class Event:
    source_id: UUID
    id: int
    txid: int | None
    entity_type: Literal["document", "workspace", "user", "chat", "membership"]
    entity_id: UUID
    workspace_id: UUID | None
    action: Literal[
        "soft_deleted", "pending_deletion", "restored", "purged", "anonymized", "deleted", "removed"
    ]
    entity_version: int | None
    occurred_at: datetime
    details: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class StorageRef:
    document_id: UUID
    run_id: UUID | None
    kind: Literal["original", "extracted_text"]
    key: str
    size_bytes: int
    sha256: str
    document_version: int


@dataclass(frozen=True, slots=True)
class Checkpoint:
    source_id: UUID
    snapshot: str
    checked_at: datetime
    count: int
    inventory_sha256: str


class Recovery(Protocol):
    def pause_gc(self, owner: UUID, ttl_s: int) -> Pause: ...
    def renew(self, pause: Pause, ttl_s: int) -> Pause: ...
    def release(self, pause: Pause) -> bool: ...
    def hold_snapshot(self, pause: Pause) -> ContextManager[Snapshot]: ...
    def list_unexported(self, limit: int = 100) -> tuple[Event, ...]: ...
    def mark_exported(self, ids: Sequence[int], receipt_sha256: str) -> int: ...
    def verify_export(self, snapshot: Snapshot, inventory: Mapping[int, str]) -> Checkpoint: ...
    def replay(self, db_snapshot: str, checkpoint: Checkpoint, events: Sequence[Event]) -> int: ...
    def mark_original_missing(self, ref: StorageRef) -> bool: ...
    def storage_refs(self) -> Iterator[StorageRef]: ...

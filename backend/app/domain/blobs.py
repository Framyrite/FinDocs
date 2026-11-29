from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, BinaryIO, Literal, Protocol
from uuid import UUID

BlobKind = Literal["original", "extracted_text"]


@dataclass(frozen=True)
class BlobKey:
    workspace_id: UUID
    document_id: UUID
    kind: BlobKind
    run_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.workspace_id, UUID) or not isinstance(self.document_id, UUID):
            raise ValueError("workspace_id and document_id must be UUID")
        if self.kind == "original":
            if self.run_id is not None:
                raise ValueError("run_id must be None for kind='original'")
        elif self.kind == "extracted_text":
            if not isinstance(self.run_id, UUID):
                raise ValueError("run_id must be UUID for kind='extracted_text'")
        else:
            raise ValueError(f"Unsupported blob kind: {self.kind!r}")

    def path(self) -> str:
        ws = str(self.workspace_id).lower()
        doc = str(self.document_id).lower()
        if self.kind == "original":
            return f"ws/{ws}/doc/{doc}/original"
        run = str(self.run_id).lower()
        return f"ws/{ws}/doc/{doc}/runs/{run}/extracted.txt"


@dataclass(frozen=True)
class BlobInfo:
    key: BlobKey
    size_bytes: int
    sha256: bytes


class BlobWriter(Protocol):
    def __enter__(self) -> BlobWriter: ...
    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None: ...
    def write(self, data: bytes) -> None: ...
    def finish(self) -> BlobInfo: ...
    def abort(self) -> None: ...


class BlobStorage(Protocol):
    def open_writer(self, key: BlobKey, max_bytes: int) -> BlobWriter: ...
    def open(self, key: BlobKey) -> BinaryIO: ...
    def open_range(self, key: BlobKey, start: int, end: int) -> BinaryIO: ...
    def delete(self, key: BlobKey) -> None: ...


class BlobRecordRepository(Protocol):
    def reserve(self, uow: Any, key: BlobKey, workspace_id: UUID, ttl: timedelta) -> None: ...
    def commit(self, uow: Any, info: BlobInfo) -> None: ...
    def schedule_delete(self, uow: Any, key: BlobKey, grace: timedelta) -> None: ...

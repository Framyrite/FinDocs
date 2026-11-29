from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

DocumentStatus = Literal["uploaded", "processing", "ready", "error"]
Role = Literal["owner", "editor", "viewer"]


class Unset:
    """Маркер непереданного аргумента в методах частичного обновления."""


UNSET = Unset()


@dataclass(frozen=True)
class AccessContext:
    user_id: UUID
    workspace_id: UUID
    role: Role
    workspace_status: Literal["active", "archived"]


@dataclass(frozen=True)
class CursorKey:
    sort_value: str | int | datetime
    id: UUID


@dataclass(frozen=True)
class Page[T]:
    items: tuple[T, ...]
    next_key: CursorKey | None
    total: int | None = None


@dataclass(frozen=True)
class UserRef:
    id: UUID
    display_name: str
    deleted: bool

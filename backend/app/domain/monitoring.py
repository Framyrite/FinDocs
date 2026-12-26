"""Low-cardinality worker metrics."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class QueueStats:
    depth: int
    oldest_wait_seconds: float
    failed_by_code: Mapping[str, int]


class Monitoring(Protocol):
    def queue_stats(self) -> QueueStats: ...

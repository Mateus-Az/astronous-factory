"""Plain values the metrics read: work items, their stage history and integration batches."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from astronous.common.errors import AstronousError

SECONDS_PER_MINUTE = 60.0
SECONDS_PER_HOUR = 3600.0


class MetricsError(AstronousError):
    """A metrics request cannot be answered as asked."""


@dataclass(frozen=True)
class Transition:
    """One stay of an item in a stage, in seconds since the epoch."""

    stage: str
    start: float
    end: float
    outcome: str | None


@dataclass(frozen=True)
class Item:
    """A unit of work. `since` is when it entered `stage`; for a finished item, when it finished."""

    id: str
    stage: str
    since: float | None
    round: int
    labels: Mapping[str, str]
    rehearsal: bool
    delivered_at: float | None
    transitions: tuple[Transition, ...]


@dataclass(frozen=True)
class Batch:
    """A group of items integrated together; `timings` are seconds per named step."""

    state: str
    time: float | None
    item_ids: tuple[str, ...]
    rejected_count: int
    timings: Mapping[str, float]
    rehearsal: bool


@dataclass(frozen=True)
class Records:
    items: tuple[Item, ...] = ()
    batches: tuple[Batch, ...] = ()
    warnings: tuple[str, ...] = field(default=())
    discarded: int = 0


@dataclass(frozen=True)
class Cycle:
    """From the first entry into the start stage to the moment the item finished."""

    start: float
    end: float

    @property
    def minutes(self) -> float:
        return (self.end - self.start) / SECONDS_PER_MINUTE

"""The values signals passes around. Plain data: nothing here reads a file, a clock or a process."""

import hashlib
from dataclasses import dataclass, field

SEVERITIES = ("low", "medium", "high", "critical")
OPEN = "open"
CLOSED = "closed"


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(severity)


@dataclass(frozen=True)
class Fact:
    """Something that happened outside the factory. One cause may report many facts."""

    project: str
    kind: str
    key: str
    title: str
    detail: str
    severity: str
    time: float
    count: int
    resolved: bool

    @property
    def cause(self) -> str:
        return f"{self.project}/{self.kind}/{self.key}"


@dataclass(frozen=True)
class Case:
    """What is known about one cause. `unnoted` counts occurrences not yet told to the open request."""

    cause: str
    request_id: str
    generation: int
    status: str
    first_seen: float
    last_seen: float
    occurrences: int
    unnoted: int
    severity: str
    last_note: float
    closed_at: float
    regressions: int


@dataclass(frozen=True)
class Ledger:
    cases: dict[str, Case] = field(default_factory=dict)
    opened: tuple[float, ...] = ()
    last_read: dict[str, float] = field(default_factory=dict)
    baselines: dict[str, tuple[float, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Limits:
    max_opens_per_window: int
    window_s: float
    max_open: int
    max_cases: int
    add_interval_s: float


@dataclass(frozen=True)
class Operation:
    """A request to open, add to or close. `id` is stable, so a sink that gets it twice can ignore the second."""

    id: str
    action: str
    request_id: str
    cause: str
    project: str
    title: str
    text: str
    done_when: str
    priority: int
    regression: bool
    previous_request_id: str


@dataclass(frozen=True)
class Plan:
    operations: tuple[Operation, ...]
    ledger: Ledger
    held: tuple[str, ...]


def request_id(cause: str, generation: int) -> str:
    digest = hashlib.sha256(cause.encode("utf-8")).hexdigest()[:12]
    return f"sig-{digest}-{generation}"

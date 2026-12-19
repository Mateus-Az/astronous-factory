"""What the engine decides about, reduced to what the rules read. Stores nothing.

A subject is a request, a batch, or something watched, such as a machine. Its work comes from the journal.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

BUILDER_SLOT = "start_agent:builder"
"""The work that opens a request: what comes after it only finishes what it began."""


class WorkStatus(StrEnum):
    OPEN = "open"
    FINISHED = "finished"
    FAILED = "failed"
    LOST = "lost"


@dataclass(frozen=True)
class Work:
    """One try of one job. It is open from the moment it is ordered, launched or not."""

    key: str
    slot: str
    """`<action kind>:<job>[:<item>]`; a slot has one open work at a time."""
    entry: int
    basis: str
    number: int
    status: WorkStatus = WorkStatus.OPEN
    offer: str = ""
    lease_until: float = 0.0
    """When whoever does it must have renewed; 0 while nobody took it."""
    ended_at: float = 0.0
    not_before: float = 0.0
    """When the provider accepts work again, as it said on failing."""
    session: str = ""
    reason: str = ""
    has_started: bool = False
    """It really ran. A start that the machine could not make is none."""


@dataclass(frozen=True)
class Subject:
    kind: str
    id: str
    stage: str
    entry: int = 1
    """Grows on every move, so it names one stay in one stage."""
    version: int = 0
    """Of the stored record. A move ordered about an older version must not be applied."""
    since: float = 0.0
    round: int = 1
    reworks: int = 0
    moves: int = 0
    """Moves since a person last decided something about it."""
    commit: str = ""
    priority: int = 0
    """Position in the queue; the lowest goes first."""
    profile: str = "default"
    repository: str = ""
    areas: tuple[str, ...] = ()
    work: tuple[Work, ...] = ()
    issued: frozenset[str] = frozenset()
    """Keys of the actions already ordered; an action is never ordered twice."""

    @property
    def key(self) -> str:
        return f"{self.kind}/{self.id}"

    @property
    def is_new(self) -> bool:
        """Tell whether it is a request whose builder never started."""
        has_started = any(work.has_started and work.slot == BUILDER_SLOT for work in self.work)
        return self.kind == "request" and self.round == 1 and not has_started

    @property
    def order(self) -> "Order":
        """Sort position: priority, then work that already started, then age, then id."""
        return (self.priority, self.is_new, self.since, self.key)

    @property
    def open_work(self) -> tuple[Work, ...]:
        return tuple(work for work in self.work if work.status is WorkStatus.OPEN)


Order = tuple[int, bool, float, str]


@dataclass(frozen=True)
class State:
    """The subjects due now, and how much of each resource the open work uses."""

    subjects: tuple[Subject, ...] = ()
    reserved: Mapping[str, int] = field(default_factory=dict)

"""What the runner needs from the rest of the factory. Implementations are chosen where the program starts."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from astronous.engine.actions import Action, ActionKind, Outcome
from astronous.engine.facts import Fact
from astronous.engine.journal import Closed, CycleRecord
from astronous.engine.subjects import State, Subject


class SubjectSource(Protocol):
    """Where requests, batches and what is watched are stored."""

    def open_keys(self) -> Iterable[str]: ...

    def load(self, keys: Sequence[str]) -> Sequence[Subject]:
        """Return the subjects that still exist; their work and issued actions are filled in by the journal."""


class Collector(Protocol):
    """Looks at one source of facts. Changes nothing."""

    def collect(self, keys: Sequence[str], now: float) -> Mapping[str, Fact]: ...


class Executor(Protocol):
    """Makes one kind of action true in the world. Never decides, and never calls another executor."""

    def find(self, action: Action) -> Outcome | None:
        """Tell whether it already happened: how it ended, None if it did not, `unknown` if nobody can tell."""

    def perform(self, action: Action) -> Outcome:
        """Do it. Raise an `AstronousError` only when nothing happened; if in doubt, return `unknown`."""


class Journal(Protocol):
    """The record of every order, written before anything happens; `journal.SqliteJournal` is one."""

    @property
    def active(self) -> frozenset[ActionKind]:
        """The kinds of action that really happen; the others are only recorded."""

    def attach(self, subjects: Iterable[Subject]) -> State: ...

    def commit(self, cycle: CycleRecord) -> tuple[Action, ...]:
        """Store the cycle and return its new orders, those to perform now."""

    def close(self, outcome: Outcome) -> Closed | None:
        """Record an end; None when the order is not open any more."""

    def unsettled(self) -> tuple[Action, ...]: ...

    def renew(self, machine: str, lease_until: float) -> int: ...


@dataclass(frozen=True)
class Ports:
    subjects: SubjectSource
    collectors: Mapping[str, Collector]
    """By the name a fact declares in `collector`."""
    executors: Mapping[ActionKind, Executor]
    """Moves and `close_work` are not here: `movers` and the journal do them."""
    movers: Mapping[str, Executor]
    """By kind of subject."""
    mask: Callable[[str], str]
    """Removes secrets from free text before it is stored."""

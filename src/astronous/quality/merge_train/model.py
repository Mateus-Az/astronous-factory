"""Values of the merge train: candidates, batches and what happened to each branch. No rule lives here."""

import math
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from astronous.common.errors import ConfigError, StateError

_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_CANDIDATE_TYPES = {
    "commit": ((str,), "a text"),
    "risk": ((str,), "a text"),
    "ready_since": ((int, float), "a number of seconds"),
    "ready": ((bool,), "true or false"),
    "urgent": ((bool,), "true or false"),
}


class Track(StrEnum):
    """Risky branches travel apart, so that one of them does not delay many safe ones."""

    STANDARD = "standard"
    ISOLATED = "isolated"


class BatchState(StrEnum):
    ASSEMBLING = "assembling"
    TESTING = "testing"
    ISOLATING = "isolating"
    READY = "ready"
    FAILED = "failed"
    BASE_BROKEN = "base_broken"
    LANDED = "landed"
    REJECTED = "rejected"


OPEN_STATES = frozenset({BatchState.ASSEMBLING, BatchState.TESTING, BatchState.ISOLATING, BatchState.READY})
HELD_STATES = frozenset({BatchState.FAILED, BatchState.BASE_BROKEN})


class EjectionKind(StrEnum):
    CONFLICT = "conflict"
    EMPTY = "empty"
    BROKEN = "broken"
    REJECTED = "rejected"
    DEPENDENCY = "dependency"
    MERGED = "merged"
    CONTAINED = "contained"
    WITHDRAWN = "withdrawn"
    CARRIER = "carrier"
    """Contains the commit of a withdrawn branch, so it would land that work too."""


FINAL_KINDS = frozenset(
    {
        EjectionKind.CONFLICT,
        EjectionKind.EMPTY,
        EjectionKind.BROKEN,
        EjectionKind.REJECTED,
        EjectionKind.CARRIER,
    }
)
"""The same commit does not come back after these; the other kinds say nothing about the commit itself."""


@dataclass(frozen=True)
class Candidate:
    """A delivered branch. The commit is frozen at delivery; a moving branch name is refused."""

    id: str
    commit: str
    risk: str = ""
    areas: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    ready_since: float = 0.0
    ready: bool = True
    urgent: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Candidate":
        """Read one entry of the candidates file.

        Raises:
            ConfigError: A field is missing, unknown or has the wrong form.
        """
        present = {name: value for name, value in data.items() if value is not None}
        try:
            lists = {name: _texts(present.get(name)) for name in ("areas", "depends_on")}
            for name, (accepted, expected) in _CANDIDATE_TYPES.items():
                if name in present and type(present[name]) not in accepted:
                    raise TypeError(f"{name} must be {expected}")
            candidate = cls(**{**present, **lists, "id": str(present["id"])})
        except (KeyError, TypeError) as error:
            raise ConfigError(f"candidate {data!r:.120} is malformed: {error}") from error
        if not math.isfinite(candidate.ready_since):
            raise ConfigError(f"candidate {candidate.id}: ready_since must be a finite number of seconds")
        if not _COMMIT.fullmatch(candidate.commit):
            raise ConfigError(
                f"candidate {candidate.id}: commit must be a full hash, not {candidate.commit!r}"
            )
        return candidate


@dataclass(frozen=True)
class Branch:
    """A branch inside a batch. `stacked_commit` is its merge commit in the stack, empty while it waits."""

    id: str
    commit: str
    depends_on: tuple[str, ...] = ()
    stacked_commit: str = ""


@dataclass(frozen=True)
class Ejection:
    id: str
    commit: str
    kind: EjectionKind
    reason: str
    files: tuple[str, ...] = ()
    excerpt: str = ""
    against: tuple[tuple[str, str], ...] = ()
    """Branches of the stack (id, commit) that changed the same files; empty when the target itself did.

    For a carrier, the withdrawn branches that it contains.
    """

    @property
    def is_final(self) -> bool:
        return self.kind in FINAL_KINDS


@dataclass(frozen=True)
class Union:
    """A conflict of pure additions, solved by keeping both sides."""

    branch: str
    file: str


@dataclass(frozen=True)
class FlakyTest:
    """A test that failed and passed on the same commit."""

    test: str
    commit: str


@dataclass(frozen=True)
class Batch:
    number: int
    track: Track
    lane: int
    state: BatchState
    base: str
    parent: int | None = None
    """The batch awaiting approval whose stack is the base of this one, if any."""
    branches: tuple[Branch, ...] = ()
    """Stacked on `base`, in order."""
    queued: tuple[Branch, ...] = ()
    ejections: tuple[Ejection, ...] = ()
    unions: tuple[Union, ...] = ()
    flaky: tuple[FlakyTest, ...] = ()
    tested_commit: str = ""
    """The head that passed the whole test run; empty when that has not happened."""
    failures: tuple[str, ...] = ()
    unisolated: tuple[str, ...] = ()
    """Suspects left when the batch ran out of runs. None of them was proved guilty."""
    runs: int = 0
    """Runner calls spent since the batch was started, restacked or resumed."""
    unstable_rounds: int = 0
    restacks: int = 0
    reason: str = ""
    infrastructure_error: str = ""
    approved_by: str = ""
    seconds: Mapping[str, float] = field(default_factory=dict)
    updated_at: float = 0.0

    @property
    def head(self) -> str:
        return self.branches[-1].stacked_commit if self.branches else self.base

    @property
    def all_branches(self) -> tuple[Branch, ...]:
        return self.branches + self.queued

    @property
    def is_open(self) -> bool:
        return self.state in OPEN_STATES

    @property
    def is_held(self) -> bool:
        """Stopped without a culprit: the same work is not tried again until something changes."""
        return self.state in HELD_STATES

    def verdict(self) -> dict[str, Any]:
        """Say which commits the tests of this batch proved, in the evidence format of `engine.state`."""
        is_tested = bool(self.tested_commit) and self.tested_commit == self.head
        return {
            "commits": {branch.id: branch.commit for branch in self.branches},
            "passed": is_tested and self.state in (BatchState.READY, BatchState.LANDED),
        }

    def to_dict(self) -> dict[str, Any]:
        """Return the stored form, which `from_dict` reads."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Batch":
        """Rebuild a stored batch.

        Raises:
            StateError: A field is missing or unknown; stored state is never guessed.
        """
        try:
            return cls(
                **{
                    **data,
                    "track": Track(data["track"]),
                    "state": BatchState(data["state"]),
                    "branches": tuple(_branch(item) for item in data["branches"]),
                    "queued": tuple(_branch(item) for item in data["queued"]),
                    "ejections": tuple(_ejection(item) for item in data["ejections"]),
                    "unions": tuple(Union(**item) for item in data["unions"]),
                    "flaky": tuple(FlakyTest(**item) for item in data["flaky"]),
                    "failures": tuple(data["failures"]),
                    "unisolated": tuple(data["unisolated"]),
                }
            )
        except (KeyError, TypeError, ValueError) as error:
            raise StateError(
                f"batch {data.get('number', '?')} in the store is malformed: {error!r}"
            ) from error


def _texts(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list | None) or not all(isinstance(item, str) for item in value or ()):
        raise TypeError(f"expected a list of texts, not {value!r}")
    return tuple(value or ())


def _branch(data: Mapping[str, Any]) -> Branch:
    return Branch(**{**data, "depends_on": tuple(data["depends_on"])})


def _ejection(data: Mapping[str, Any]) -> Ejection:
    against = tuple((branch, commit) for branch, commit in data["against"])
    values = {**data, "kind": EjectionKind(data["kind"]), "files": tuple(data["files"]), "against": against}
    return Ejection(**values)


@dataclass(frozen=True)
class LedgerEntry:
    """What closed batches proved about a branch: the commit that landed, and the last refusal."""

    landed_commit: str = ""
    ejection: Ejection | None = None
    ejected_in: int = 0
    """Number of the batch that refused it."""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "LedgerEntry":
        ejection = _ejection(data["ejection"]) if data["ejection"] else None
        return cls(data["landed_commit"], ejection, data["ejected_in"])

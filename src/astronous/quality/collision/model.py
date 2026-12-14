"""Plain values that cross the module boundary. No behavior beyond serialization."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from astronous.common.errors import AstronousError, StateError

BASE = "base"
"""Name of the base branch in a report; no other branch may use it."""

SEVERITIES = ("low", "medium", "high")

OPPOSITE_CHANGE = "opposite_change"
GIT_CONFLICT = "git_conflict"
SAME_SCOPE = "same_scope"
DUPLICATE_ENTRY = "duplicate_entry"
SAME_FILE = "same_file"

# Most serious first: reports follow this order.
SEVERITY_OF = {
    OPPOSITE_CHANGE: "high",
    GIT_CONFLICT: "high",
    SAME_SCOPE: "medium",
    DUPLICATE_ENTRY: "medium",
    SAME_FILE: "low",
}


class UnreadableBranchError(AstronousError):
    """A branch cannot be compared now. Reported as unchecked, never as free of collisions."""


@dataclass(frozen=True)
class Branch:
    """A live branch: a worktree, or a `ref` inside the repository at `path`."""

    name: str
    path: Path
    ref: str | None = None


@dataclass(frozen=True)
class BranchRecord:
    """What the next incremental scan needs to know about a branch without reading it again."""

    repository: str
    base: str
    files: tuple[str, ...]


@dataclass(frozen=True)
class Collision:
    """One place where two branches meet. `lines` are numbered in their common ancestor."""

    key: str
    kind: str
    severity: str
    sides: tuple[str, str]
    path: str
    scope: str
    symbols: tuple[str, ...]
    lines: Mapping[str, tuple[int, int] | None]
    evidence: Mapping[str, str]
    summary: str
    advice: str


@dataclass(frozen=True)
class Unchecked:
    """Branches that could not be compared, and why."""

    sides: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class Report:
    collisions: tuple[Collision, ...] = ()
    unchecked: tuple[Unchecked, ...] = ()
    branches: Mapping[str, BranchRecord] = field(default_factory=dict)

    def at_least(self, severity: str) -> tuple[Collision, ...]:
        """Return the collisions at or above a severity."""
        threshold = SEVERITIES.index(severity)
        return tuple(item for item in self.collisions if SEVERITIES.index(item.severity) >= threshold)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Report":
        """Rebuild a stored report.

        Raises:
            StateError: The data was not written by `to_dict`.
        """
        try:
            return cls(
                collisions=tuple(_collision(item) for item in data["collisions"]),
                unchecked=tuple(
                    Unchecked(tuple(item["sides"]), item["reason"]) for item in data["unchecked"]
                ),
                branches={
                    name: BranchRecord(item["repository"], item["base"], tuple(item["files"]))
                    for name, item in data["branches"].items()
                },
            )
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise StateError(f"stored collision report is malformed ({error!r}); run a full scan") from error


def _collision(data: Mapping[str, Any]) -> Collision:
    first, second = data["sides"]
    lines = {name: (span[0], span[1]) if span else None for name, span in data["lines"].items()}
    return Collision(**{**data, "sides": (first, second), "symbols": tuple(data["symbols"]), "lines": lines})

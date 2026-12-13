"""The values the rules work on: a request, its JSON form and the facts observed around it. Holds no rule."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from astronous.common.errors import StateError


class ExecutionStatus(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"
    LOST = "lost"


@dataclass(frozen=True)
class Execution:
    """One role working on a request.

    `handle` identifies whoever does the work and is opaque here: a process on this machine, a lease on another.
    """

    role: str
    status: ExecutionStatus = ExecutionStatus.RUNNING
    handle: str = ""
    started_at: float = 0.0
    infrastructure_failures: int = 0
    retry_after: float = 0.0
    reason: str = ""
    session: str = ""
    worktree: str = ""


@dataclass(frozen=True)
class Branch:
    """What Git last said about the branch of a request. Commits are read from Git, never typed in."""

    name: str
    commit: str = ""
    start_commit: str = ""
    """Where the round began; nothing up to here counts as work of this round."""
    work_commit: str = ""
    """Last commit seen with work of its own outside the base."""
    ahead: int = 0
    """Commits outside the base, merge commits included."""
    missing: int = 0
    """Commits outside the base, merge commits left out."""
    merged: bool = False
    merge_reason: str = ""


@dataclass(frozen=True)
class Move:
    source: str
    to: str
    at: float
    reason: str
    commit: str


@dataclass(frozen=True)
class Request:
    id: str
    stage: str
    branch: Branch
    title: str = ""
    round: int = 1
    reworks: int = 0
    since: float = 0.0
    evidence_after: float = 0.0
    """Files written before this moment are leftovers or drafts, not evidence."""
    reason: str = ""
    depends_on: tuple[str, ...] = ()
    repository: str = ""
    base_ref: str = ""
    executions: Mapping[str, Execution] = field(default_factory=dict)
    history: tuple[Move, ...] = ()


@dataclass(frozen=True)
class Facts:
    """What was observed outside the request just before deciding."""

    now: float
    alive: frozenset[str] = frozenset()
    """Handles of the executions that still work."""
    commit_changed: bool = False
    blocker: str = ""
    """Why a dependency keeps the request in the queue; empty when nothing does."""


def to_record(request: Request) -> dict[str, Any]:
    return asdict(request)


def from_record(record: Any) -> Request:
    """Rebuild a request from its JSON form.

    Raises:
        StateError: A field is missing, unknown or malformed.
    """
    try:
        executions = {
            role: Execution(**{**item, "status": ExecutionStatus(item["status"])})
            for role, item in record["executions"].items()
        }
        return Request(
            **{
                **record,
                "branch": Branch(**record["branch"]),
                "depends_on": tuple(record["depends_on"]),
                "executions": executions,
                "history": tuple(Move(**item) for item in record["history"]),
            }
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise StateError(f"the stored request is malformed: {error!r}; restore it from a backup") from error

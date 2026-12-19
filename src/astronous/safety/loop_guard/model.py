"""Values that cross the module boundary: events in, verdicts out.

Holds no decision and touches no disk.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Any

from astronous.safety.loop_guard.errors import EventError


class Action(StrEnum):
    """What the caller should do, from mildest to strictest. The guard never does it itself."""

    FOLLOW = "follow"
    WARN = "warn"
    BLOCK = "block"
    INTERRUPT = "interrupt"
    ESCALATE = "escalate"
    HALT = "halt"


SEVERITY = tuple(Action)


class Kind(StrEnum):
    NONE = "none"
    SAME_CALL = "same_call"
    SAME_ERROR = "same_error"
    NO_CHANGE = "no_change"
    MISSING_WORKTREE = "missing_worktree"


@dataclass(frozen=True)
class AgentId:
    """One agent: a task, one session of it, and optionally one sub-agent inside the session."""

    task: str
    session: str
    agent: str = ""

    def key(self) -> str:
        """Return a text that no other agent has, whatever characters the names contain."""
        parts = (self.task, self.session, self.agent)
        return "|".join(part.replace("\\", "\\\\").replace("|", "\\|") for part in parts)


@dataclass(frozen=True)
class Event:
    """One tool call of an agent, as reported by whatever watches the agent.

    `writes` overrides the guess made from the tool and command. `at` defaults to the clock of the guard.
    """

    task: str
    session: str
    agent: str = ""
    tool: str = ""
    arguments: Any = None
    work_dir: str | None = None
    result: Any = None
    error: str = ""
    exit_code: int | None = None
    diff_signature: str | None = None
    writes: bool | None = None
    read_only: bool = False
    waiting: bool = False
    at: float | None = None

    @property
    def agent_id(self) -> AgentId:
        return AgentId(self.task, self.session, self.agent)

    @classmethod
    def from_mapping(cls, data: object) -> "Event":
        """Build an event from parsed JSON.

        Raises:
            EventError: `data` is not an object, has an unknown key, misses `task` or `session`, or has a wrong type.
        """
        if not isinstance(data, Mapping):
            raise EventError("an event must be a JSON object with at least `task` and `session`")
        known = {item.name: item for item in fields(cls)}
        unknown = sorted(set(data) - set(known))
        if unknown:
            raise EventError(f"unknown event field(s) {unknown}; allowed: {sorted(known)}")
        for name in ("task", "session"):
            if not isinstance(data.get(name), str) or not data[name]:
                raise EventError(f"event field `{name}` must be a non-empty string")
        for name, expected in _TYPES.items():
            if name in data and data[name] is not None and not isinstance(data[name], expected):
                raise EventError(f"event field `{name}` must be {expected[0].__name__}, not {data[name]!r}")
        return cls(**{name: value for name, value in data.items() if value is not None})


_TYPES: dict[str, tuple[type, ...]] = {
    "agent": (str,),
    "tool": (str,),
    "work_dir": (str,),
    "error": (str,),
    "exit_code": (int,),
    "diff_signature": (str,),
    "writes": (bool,),
    "read_only": (bool,),
    "waiting": (bool,),
    "at": (int, float),
}


@dataclass(frozen=True)
class Step:
    """A finished tool call, reduced to signatures. The window keeps these, never full output."""

    call: str
    result: str | None
    error: str | None
    writes: bool
    read_tool: bool
    neutral: bool
    waiting: bool
    at: float
    label: str


@dataclass(frozen=True)
class Worktree:
    """What the guard knows about the agent's working copy at check time."""

    path: str
    exists: bool
    fingerprint: str | None = None


@dataclass(frozen=True)
class Verdict:
    """The guard's answer. `changed` is true the first time this kind and action appear in a row."""

    action: Action = Action.FOLLOW
    kind: Kind = Kind.NONE
    repetitions: int = 0
    reason: str = ""
    guidance: str = ""
    call_signature: str | None = None
    result_signature: str | None = None
    error_signature: str | None = None
    changed: bool = False
    diagnostic: str = ""

    @property
    def in_loop(self) -> bool:
        return self.kind is not Kind.NONE

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.value,
            "in_loop": self.in_loop,
            "kind": self.kind.value,
            "repetitions": self.repetitions,
            "reason": self.reason,
            "guidance": self.guidance,
            "call_signature": self.call_signature,
            "result_signature": self.result_signature,
            "error_signature": self.error_signature,
            "changed": self.changed,
            "diagnostic": self.diagnostic,
        }

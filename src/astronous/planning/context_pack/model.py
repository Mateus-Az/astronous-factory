"""Plain values that cross the module boundary. No behavior beyond parsing raw mappings."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Keep = Literal["head", "tail"]
MODES = ("build", "review", "resume")


def strings(value: Any) -> tuple[str, ...]:
    """Read a scalar or a list as a tuple of strings; anything else is empty."""
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list | tuple):
        return tuple(str(item) for item in value)
    return ()


def number(value: Any) -> float | None:
    finite = isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
    return float(value) if finite else None


@dataclass(frozen=True)
class Attempt:
    time: str
    provider: str
    outcome: str
    reason: str


@dataclass(frozen=True)
class Task:
    id: str
    title: str = ""
    text: str = ""
    areas: tuple[str, ...] = ()
    criteria: tuple[str, ...] = ()
    risk: str = ""
    surfaces: tuple[str, ...] = ()
    branch: str = ""
    predecessors: tuple[str, ...] = ()
    attempts: tuple[Attempt, ...] = ()
    state: str = ""
    workspace: str = ""
    notes_dir: str = ""

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any], task_id: str | None = None) -> "Task":
        attempts = raw.get("attempts")
        return cls(
            id=str(task_id or raw.get("id", "")),
            title=str(raw.get("title") or ""),
            text=str(raw.get("text") or ""),
            areas=strings(raw.get("areas")),
            criteria=strings(raw.get("criteria")),
            risk=str(raw.get("risk") or ""),
            surfaces=strings(raw.get("surfaces")),
            branch=str(raw.get("branch") or ""),
            predecessors=strings(raw.get("after")),
            attempts=tuple(_attempt(item) for item in attempts if isinstance(item, Mapping))
            if isinstance(attempts, list)
            else (),
            state=str(raw.get("stage") or ""),
            workspace=str(raw.get("workspace") or ""),
            notes_dir=str(raw.get("notes_dir") or ""),
        )


def _attempt(raw: Mapping[str, Any]) -> Attempt:
    time, provider, outcome = (str(raw.get(key) or "?") for key in ("time", "provider", "outcome"))
    return Attempt(time, provider, outcome, str(raw.get("reason") or ""))


@dataclass(frozen=True)
class Message:
    id: str
    recipient: str
    sender: str
    text: str
    priority: str = "normal"
    state: str = "pending"
    created_at: float = 0.0
    deadline: float | None = None
    deliver_after: float | None = None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "Message":
        return cls(
            id=str(raw.get("id", "")),
            recipient=str(raw.get("recipient", "")),
            sender=str(raw.get("sender") or "?"),
            text=str(raw.get("text") or ""),
            priority=str(raw.get("priority") or "normal"),
            state=str(raw.get("state") or "pending"),
            created_at=number(raw.get("created_at")) or 0.0,
            deadline=number(raw.get("deadline")),
            deliver_after=number(raw.get("deliver_after")),
        )


@dataclass(frozen=True)
class Lesson:
    id: str
    rule: str
    level: str = "?"
    state: str = "active"
    files: tuple[str, ...] = ()
    topics: tuple[str, ...] = ()
    environments: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "Lesson":
        return cls(
            id=str(raw.get("id", "")),
            rule=str(raw.get("rule") or ""),
            level=str(raw.get("level") or "?"),
            state=str(raw.get("state") or "active"),
            files=strings(raw.get("files")),
            topics=strings(raw.get("topics")),
            environments=strings(raw.get("environments")),
        )


@dataclass(frozen=True)
class Neighbor:
    """Another task that is running now, with what it changed and what it asked for."""

    id: str
    areas: tuple[str, ...] = ()
    touched: tuple[str, ...] = ()
    requests: str = ""

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "Neighbor":
        return cls(
            str(raw.get("id", "")),
            strings(raw.get("areas")),
            strings(raw.get("touched")),
            str(raw.get("requests") or ""),
        )


@dataclass(frozen=True)
class WorkspaceState:
    base_sha: str
    base_ref: str
    last_commit: str
    diff_summary: str
    touched: tuple[str, ...]
    denied: tuple[str, ...]


@dataclass(frozen=True)
class RuleFile:
    path: str
    digest: str
    modified_at: float


@dataclass(frozen=True)
class TargetFile:
    name: str
    text: str | None
    problem: str | None


@dataclass(frozen=True)
class LogTail:
    name: str
    exit_code: str
    text: str


@dataclass(frozen=True)
class Delivery:
    task_id: str
    path: str
    text: str | None


@dataclass(frozen=True)
class Facts:
    """Everything read from disk and git for one task. Decisions use only this."""

    task: Task
    workspace: Path
    state: WorkspaceState | None
    messages: tuple[Message, ...]
    lessons: tuple[Lesson, ...]
    neighbors: tuple[Neighbor, ...]
    rules: tuple[RuleFile, ...]
    deliveries: tuple[Delivery, ...]
    own_requests: str
    own_contract: str
    notes: str
    blocked: str
    findings: tuple[str, ...]
    gate_report: str
    targets: tuple[TargetFile, ...]
    logs: tuple[LogTail, ...]
    warnings: tuple[str, ...]
    area_files: tuple[str, ...] = ()
    """What the areas of the task stand for, when they are folders or patterns and it is a short list."""


@dataclass(frozen=True)
class Item:
    section: int
    name: str | None
    text: str
    keep: Keep = "head"
    source: str | None = None


@dataclass(frozen=True)
class Omission:
    name: str
    size: int
    lines: int
    reason: str

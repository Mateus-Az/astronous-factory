"""Plain values that cross the module boundary. No behavior beyond serialization."""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from astronous.common.errors import AstronousError

ACCEPTED = "accepted"
SPLIT = "split"
REFUSED = "refused"


class MalformedRequestError(AstronousError):
    """The request is not a mapping of slices; fix the file and run again."""


@dataclass(frozen=True)
class QueueTask:
    """A task already in the queue, as far as the decomposer needs to know."""

    id: str
    areas: tuple[str, ...] = ()
    state: str = "queue"
    """Its stage in `engine.state`."""
    items: tuple[str, ...] = ()
    risk: str = "medium"
    surfaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class Request:
    """A request already cut into slices. Slices stay raw until validated."""

    summary: str
    slices: Sequence[Mapping[str, Any]]
    parent: str | None = None
    strategy: str = "vertical"


@dataclass(frozen=True)
class Task:
    """A validated slice, ready to be queued."""

    id: str
    title: str
    text: str
    areas: tuple[str, ...]
    criteria: tuple[str, ...]
    estimate_minutes: int
    risk: str
    surfaces: tuple[str, ...]
    after: tuple[str, ...] = ()
    items: tuple[str, ...] = ()
    phase: str | None = None
    parent: str | None = None
    continues_from: str | None = None
    waits_for: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decision:
    """What the decomposer decided, with every reason."""

    id: str
    created_at: str
    summary: str
    outcome: str
    reason: str
    parent: str | None = None
    order: tuple[str, ...] = ()
    tasks: tuple[Task, ...] = ()
    errors: tuple[str, ...] = field(default=())
    warnings: tuple[str, ...] = field(default=())

    def to_dict(self) -> dict[str, Any]:
        """Return plain data; optional task fields that are empty are left out."""
        data = asdict(self)
        data["tasks"] = [
            {key: value for key, value in task.items() if value or key == "estimate_minutes"}
            for task in data["tasks"]
        ]
        return data

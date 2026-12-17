"""What a lesson is, as stored. Values only: no rule about when one is created, found or retired."""

from dataclasses import dataclass
from typing import Any

from astronous.common.errors import AstronousError, StateError

LEVELS = ("structure", "check", "test", "warning")
"""How a failure can be fixed, strongest first. A warning is the last resort: judgment no script covers."""

STATES = ("active", "proposal", "replaced", "promoted", "archived", "ignored")
LIVE_STATES = ("active", "proposal")
HIDDEN_STATES = ("replaced", "promoted", "archived", "ignored")
MARKABLE_STATES = ("active", "promoted", "archived", "ignored")


class LessonError(AstronousError):
    """A lesson was refused, or a lesson operation cannot be done. The message says how to fix it."""


@dataclass(frozen=True)
class Evidence:
    """One occurrence of the failure a lesson describes."""

    source_id: str
    occurred_at: float
    minutes: float
    detail: str


@dataclass(frozen=True)
class Lesson:
    id: str
    title: str
    symptom: str
    rule: str
    level: str
    files: tuple[str, ...]
    topics: tuple[str, ...]
    environments: tuple[str, ...]
    state: str
    automatic: bool
    created_at: float
    updated_at: float
    applied_at: float | None
    occurrences: int
    total_minutes: float
    evidence: tuple[Evidence, ...]
    check_target: str | None = None
    replaced_by: str | None = None
    replaced_at: float | None = None
    ref: str | None = None
    note: str | None = None
    project: str = ""
    """The project it was learned on; empty for a lesson stored before projects were recorded."""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Lesson":
        """Rebuild a stored lesson.

        Raises:
            StateError: A field is missing or unknown; stored state is never guessed.
        """
        try:
            fields = dict(data)
            fields["evidence"] = tuple(Evidence(**item) for item in data["evidence"])
            for name in ("files", "topics", "environments"):
                fields[name] = tuple(data[name])
            return cls(**fields)
        except (KeyError, TypeError) as error:
            raise StateError(
                f"lesson {data.get('id', '?')} in the store is malformed ({error!r}); fix or remove that entry"
            ) from error

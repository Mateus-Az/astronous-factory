"""Turns raw input into a valid submission, or refuses it. Decides nothing about what to do with it."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.knowledge.lessons.model import LEVELS, LessonError
from astronous.knowledge.lessons.text import clean, fold

ENTRY_STATES = ("active", "proposal")
MAX_ID_CHARS = 60
_BROAD_GLOBS = ("*", "**", "/", ".")


@dataclass(frozen=True)
class Submission:
    """A lesson as offered by a person or by `extract`, before it meets the store."""

    id: str
    title: str
    symptom: str
    rule: str
    level: str
    files: tuple[str, ...]
    topics: tuple[str, ...]
    environments: tuple[str, ...]
    source_id: str
    minutes: float
    check_target: str | None
    state: str
    occurred_at: float | None
    automatic: bool = False
    project: str = ""


def parse_submission(raw: Mapping[str, Any], max_rule_chars: int) -> Submission:
    """Validate a raw mapping.

    Raises:
        LessonError: Evidence or scope is missing, or a field is out of range. Nothing is stored.
    """
    submission = Submission(
        id=clean(raw.get("id"), MAX_ID_CHARS),
        title=clean(raw.get("title"), 120),
        symptom=clean(raw.get("symptom"), 400),
        rule=clean(raw.get("rule"), 10_000),
        level=str(raw.get("level")),
        files=tuple(clean(item, 200) for item in _items(raw, "files")),
        topics=tuple(sorted({fold(clean(item, 200)) for item in _items(raw, "topics")})),
        environments=tuple(sorted({fold(clean(item, 80)) for item in _items(raw, "environments")})),
        source_id=clean(raw.get("source_id"), 80),
        minutes=raw.get("minutes") or 0,
        check_target=clean(raw.get("check_target"), 80) or None,
        state=raw.get("state") or "active",
        occurred_at=raw.get("occurred_at"),
        automatic=bool(raw.get("automatic", False)),
        project=clean(raw.get("project"), 80),
    )
    problem = _problem(submission, max_rule_chars)
    if problem:
        raise LessonError(f"lesson refused: {problem}")
    return submission


def _items(raw: Mapping[str, Any], name: str) -> list[str]:
    value = raw.get(name) or []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list | tuple):
        raise LessonError(f"lesson refused: `{name}` must be a list of text")
    return [str(item) for item in value if str(item).strip()]


def _problem(item: Submission, max_rule_chars: int) -> str | None:
    """Return why the submission is not acceptable, or None."""
    if not item.source_id or not item.symptom:
        return "`source_id` and `symptom` are required: a lesson needs the evidence it came from"
    if not item.rule or len(item.rule) > max_rule_chars:
        return f"`rule` must be 1 to {max_rule_chars} characters; shorten it to one action"
    if item.level not in LEVELS:
        return f"`level` must be one of {', '.join(LEVELS)}"
    if not item.files and not item.topics:
        return "no scope: give `files` or `topics` so the lesson can be found"
    if item.state not in ENTRY_STATES:
        return f"`state` on entry must be one of {', '.join(ENTRY_STATES)}"
    if item.check_target and item.level not in ("check", "test"):
        return "`check_target` only fits level `check` or `test`; a warning is what no script covers"
    if not _is_number(item.minutes) or item.minutes < 0:
        return "`minutes` must be a number of at least 0"
    if item.occurred_at is not None and not _is_number(item.occurred_at):
        return "`occurred_at` must be seconds since the epoch"
    if any(pattern.strip() in _BROAD_GLOBS for pattern in item.files):
        return "a file pattern that matches everything finds nothing in particular; name a folder or file"
    return None


def _is_number(value: object) -> bool:
    """A real, finite number: NaN or infinity would poison every total they are added to."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)

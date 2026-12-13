"""Turns what a source printed into facts. Bad entries are counted and skipped, never guessed."""

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.common.errors import StateError
from astronous.observability.signals.model import SEVERITIES, Fact

MAX_TITLE = 200
MAX_DETAIL = 4000
MAX_KEY = 200
_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class Batch:
    facts: tuple[Fact, ...]
    skipped: int
    measurements: tuple[Mapping[str, Any], ...]


def parse_batch(text: str, now: float, max_facts: int) -> Batch:
    """Read `[...]`, `{"facts": [...]}` or one JSON object per line.

    Raises:
        StateError: The text is not JSON, or holds more than `max_facts` entries.
    """
    entries = _entries(text)
    if len(entries) > max_facts:
        raise StateError(f"source printed {len(entries)} entries; the limit is {max_facts}")
    facts: list[Fact] = []
    measurements: list[Mapping[str, Any]] = []
    skipped = 0
    for entry in entries:
        if isinstance(entry, dict) and "samples" in entry:
            measurements.append(entry)
            continue
        fact = _fact(entry, now)
        if fact is None:
            skipped += 1
        else:
            facts.append(fact)
    return Batch(tuple(facts), skipped, tuple(measurements))


def _entries(text: str) -> list[Any]:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        value = json.loads(stripped)
    except ValueError:
        return _lines(stripped)
    if isinstance(value, dict) and isinstance(value.get("facts"), list):
        return list(value["facts"])
    return value if isinstance(value, list) else [value]


def _lines(text: str) -> list[Any]:
    try:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    except ValueError as error:
        raise StateError(
            f"source output is not JSON ({error}); print a list, an object or one object per line"
        ) from error


def _fact(entry: Any, now: float) -> Fact | None:
    if not isinstance(entry, dict):
        return None
    project, kind = entry.get("project"), entry.get("kind")
    key, title = entry.get("key"), entry.get("title")
    if not (
        isinstance(project, str) and isinstance(kind, str) and isinstance(key, str) and isinstance(title, str)
    ):
        return None
    if not (_name(project) and _name(kind) and _text(key) and _text(title)):
        return None
    severity = entry.get("severity", "medium")
    count = entry.get("count", 1)
    resolved = entry.get("resolved", False)
    when = _time(entry.get("time"), now)
    if severity not in SEVERITIES or when is None or not _count(count) or not isinstance(resolved, bool):
        return None
    detail = entry.get("detail", "")
    if not isinstance(detail, str):
        return None
    return Fact(
        project,
        kind,
        _clean(key, MAX_KEY),
        _clean(title, MAX_TITLE),
        _clean(detail, MAX_DETAIL),
        severity,
        when,
        count,
        resolved,
    )


def _name(value: Any) -> bool:
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(_clean(value, MAX_KEY).strip())


def _count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 1_000_000


def _time(value: Any, now: float) -> float | None:
    if value is None:
        return now
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _clean(text: str, limit: int) -> str:
    return _CONTROL.sub(" ", text).replace("\r", "")[:limit]

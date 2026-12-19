"""Turns failure records into lesson proposals by cause, and notices when a source of records went missing or shrank.

Reading the factory's own artifacts into failure records is an adapter's job; this module only knows the record format.
"""

import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.knowledge.lessons.intake import MAX_ID_CHARS
from astronous.knowledge.lessons.model import LessonError
from astronous.knowledge.lessons.settings import Cause
from astronous.knowledge.lessons.text import clean, stable_slug

_PATH = re.compile(r"[\w.+-]+(?:/[\w.+-]+)+\.\w+")
_WORD = re.compile(r"[\w.+/-]+")
_LONGEST_PATH = 300
_MOST_READ = 20_000
_MAX_FILES = 6


def find_paths(text: str) -> list[str]:
    """Return the files a text names with at least one folder.

    The cost of the pattern grows with the square of a word, so a word no path can be, and what follows the
    first characters of a huge text, is not looked at.
    """
    # A log may come from a Windows machine, also on Linux.
    words = _WORD.findall(text[:_MOST_READ].replace("\\", "/"))
    return [path for word in words if len(word) <= _LONGEST_PATH for path in _PATH.findall(word)]


@dataclass(frozen=True)
class FailureRecord:
    """One failure, as one JSON line: `{"source_id", "at", "minutes", "text", "target", "cause"}`."""

    source_id: str
    at: float
    minutes: float
    text: str
    target: str | None
    cause: str | None


def parse_records(lines: Iterable[str]) -> tuple[list[FailureRecord], int]:
    """Read JSON lines. Returns the records and how many lines were not a usable record."""
    records, skipped = [], 0
    for line in lines:
        if not line.strip():
            continue
        record = _parse_line(line)
        if record is None:
            skipped += 1
        else:
            records.append(record)
    return records, skipped


def _parse_line(line: str) -> FailureRecord | None:
    try:
        data = json.loads(line)
        record = FailureRecord(
            source_id=str(data["source_id"]),
            at=float(data.get("at") or 0),
            minutes=float(data.get("minutes") or 0),
            text=str(data["text"]),
            target=str(data["target"]) if data.get("target") else None,
            cause=str(data["cause"]) if data.get("cause") else None,
        )
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return None
    return record if math.isfinite(record.at) and math.isfinite(record.minutes) else None


def to_raw_submission(record: FailureRecord, causes: Sequence[Cause]) -> dict[str, Any] | None:
    """Build the raw lesson for a record, or None when no configured cause recognizes it."""
    cause = _find_cause(record, causes)
    if cause is None:
        return None
    prefix = f"auto-{cause.name}"
    suffix = (
        f"-{stable_slug(record.target, MAX_ID_CHARS - len(prefix) - 1)}"
        if cause.per_target and record.target
        else ""
    )
    return {
        "id": f"{prefix}{suffix}",
        "title": f"{cause.name}: {record.target or 'see evidence'}",
        "symptom": record.text,
        "rule": cause.rule,
        "level": "warning",
        "files": find_paths(clean(record.text, 2_000))[:_MAX_FILES],
        "topics": [cause.name, *([record.target] if record.target else [])],
        "source_id": record.source_id,
        "minutes": record.minutes,
        "state": "proposal",
        "occurred_at": record.at,
        "automatic": True,
    }


def _find_cause(record: FailureRecord, causes: Sequence[Cause]) -> Cause | None:
    if record.cause:
        return next((cause for cause in causes if cause.name == record.cause), None)
    return next((cause for cause in causes if re.search(cause.pattern, record.text, re.IGNORECASE)), None)


def inspect_sources(marks: Mapping[str, int], lines_by_source: Mapping[str, int | None]) -> tuple[str, ...]:
    """Compare each source with what was read last time; return the sources never seen.

    A source that vanished or has fewer lines than before is not "nothing new": it means a journal was lost
    or truncated.

    Raises:
        LessonError: A source that was read before is missing, unreadable or shorter than the last time.
    """
    shrunk = [
        f"{source} has {count if count is not None else 'no readable'} lines, last read {marks[source]}"
        for source, count in lines_by_source.items()
        if source in marks and (count or 0) < marks[source]
    ]
    if shrunk:
        raise LessonError("source shrank: " + "; ".join(shrunk) + "; restore it before extracting again")
    return tuple(source for source, count in lines_by_source.items() if count is None and source not in marks)

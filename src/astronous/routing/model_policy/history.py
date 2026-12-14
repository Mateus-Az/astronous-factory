"""Measured results of past tasks, and the statistics the chooser reads from them.

Every started task is one record, failures included: leaving out the ones that stalled or came back
for rework would make a cheap, fragile setting look better than a steady one. Reading and writing a
file is the only I/O here; the statistics are pure.
"""

import json
import math
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import StateError


@dataclass(frozen=True)
class Outcome:
    kind: str
    role: str
    provider: str
    model: str
    effort: str | None
    """None when the log of the agent does not say; such a run counts for no setting."""
    first_try_ok: bool
    task_id: str | None = None
    minutes: float | None = None
    tokens: float | None = None


@dataclass(frozen=True)
class GroupStats:
    provider: str
    model: str
    effort: str
    samples: int
    first_try_ok: int
    first_try_rate: float
    minutes_p50: float | None
    tokens_p50: float | None


def group_outcomes(outcomes: Iterable[Outcome]) -> list[GroupStats]:
    """Summarize outcomes per (provider, model, effort), sorted so input order never matters."""
    groups: dict[tuple[str, str, str], list[Outcome]] = defaultdict(list)
    for outcome in outcomes:
        if outcome.effort is not None:
            groups[(outcome.provider, outcome.model, outcome.effort)].append(outcome)
    return [_stats(key, members) for key, members in sorted(groups.items())]


def _stats(key: tuple[str, str, str], members: list[Outcome]) -> GroupStats:
    passed = sum(outcome.first_try_ok for outcome in members)
    return GroupStats(
        provider=key[0],
        model=key[1],
        effort=key[2],
        samples=len(members),
        first_try_ok=passed,
        first_try_rate=passed / len(members),
        minutes_p50=_median([outcome.minutes for outcome in members]),
        tokens_p50=_median([outcome.tokens for outcome in members]),
    )


def _median(values: list[float | None]) -> float | None:
    measured = [value for value in values if value is not None]
    return statistics.median(measured) if measured else None


def read_history(path: Path) -> list[Outcome]:
    """Read the history file; a missing file is an empty history.

    When a task id appears more than once for the same kind and role, the last record is its outcome.

    Raises:
        StateError: A line is not a valid record. Corrupt history is never read as empty.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    outcomes = [_read_line(path, number, line) for number, line in enumerate(lines, 1) if line.strip()]
    latest = {_identity(outcome): outcome for outcome in outcomes if outcome.task_id}
    return [outcome for outcome in outcomes if not outcome.task_id or latest[_identity(outcome)] is outcome]


def _identity(outcome: Outcome) -> tuple[str, str, str | None]:
    return outcome.kind, outcome.role, outcome.task_id


def append_outcome(path: Path, outcome: Outcome) -> None:
    """Append one result.

    Raises:
        StateError: The result could not be read back; nothing is written, so the history stays readable.
    """
    record = {key: value for key, value in asdict(outcome).items() if value is not None}
    outcome_from_mapping(record, "outcome")
    files.append_line(path, json.dumps(record, ensure_ascii=False, sort_keys=True))


def _read_line(path: Path, number: int, line: str) -> Outcome:
    where = f"{path} line {number}"
    try:
        raw = json.loads(line)
    except ValueError as error:
        raise StateError(f"{where} is not valid JSON ({error}); fix or remove that line") from error
    return outcome_from_mapping(raw, where)


def outcome_from_mapping(raw: Any, where: str) -> Outcome:
    """Build a record from decoded JSON, naming `where` in every error."""
    if not isinstance(raw, Mapping):
        raise StateError(f"{where} must be a JSON object")
    texts = {key: _text(raw, key, where) for key in ("kind", "role", "provider", "model")}
    if not isinstance(raw.get("first_try_ok"), bool):
        raise StateError(f"{where}: `first_try_ok` must be true or false")
    task_id = raw.get("task_id")
    if task_id is not None and not isinstance(task_id, str):
        raise StateError(f"{where}: `task_id` must be text")
    return Outcome(
        **texts,
        effort=None if raw.get("effort") is None else _text(raw, "effort", where),
        first_try_ok=raw["first_try_ok"],
        task_id=task_id,
        minutes=_measure(raw, "minutes", where),
        tokens=_measure(raw, "tokens", where),
    )


def _text(raw: Mapping[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise StateError(f"{where}: `{key}` must be a non-empty text")
    return value


def _measure(raw: Mapping[str, Any], key: str, where: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise StateError(f"{where}: `{key}` must be a number of at least 0")
    return float(value)

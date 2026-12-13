"""Reads work-item and batch records from disk and cleans them. Never aborts on one bad file."""

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.observability.metrics.model import Batch, Item, Records, Transition
from astronous.observability.metrics.settings import Settings


def load_records(root: Path, settings: Settings) -> Records:
    """Load every item and batch under `root`; unreadable or malformed files become warnings."""
    warnings: list[str] = []
    discarded = 0
    items: list[Item] = []
    for name, raw in _read_json_files(root, settings.items_glob, warnings):
        item, dropped = parse_item(raw, name, warnings)
        discarded += dropped
        if item:
            items.append(item)
    batches = [
        parse_batch(raw)
        for _, raw in _read_json_files(root, settings.batches_glob, warnings)
        if raw is not None
    ]
    return Records(tuple(items), tuple(b for b in batches if b), tuple(warnings), discarded)


def parse_item(raw: Any, name: str, warnings: list[str]) -> tuple[Item | None, int]:
    """Return the item and the number of history entries dropped as invalid."""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
        warnings.append(f"{name}: record without a text id, ignored")
        return None, 0
    transitions, dropped = _clean_history(_as_stays(raw.get("history")))
    item = Item(
        id=raw["id"],
        stage=str(raw.get("stage", "")),
        since=number(raw.get("since")),
        round=raw["round"] if isinstance(raw.get("round"), int) else 1,
        labels={**({"risk": str(raw["risk"])} if raw.get("risk") else {}), **_labels(raw.get("labels"))},
        rehearsal=raw.get("rehearsal") is True,
        delivered_at=number(raw.get("delivered_at")),
        transitions=transitions,
    )
    return item, dropped


def parse_batch(raw: Any) -> Batch | None:
    if not isinstance(raw, dict):
        return None
    return Batch(
        state=str(raw.get("state", "")),
        time=number(raw.get("updated_at")),
        item_ids=_ids(raw.get("branches")),
        rejected_count=len(_ids(raw.get("ejections"))),
        timings=_timings(raw.get("seconds")),
        rehearsal=raw.get("rehearsal") is True,
    )


def number(value: Any) -> float | None:
    """Return the value as a finite float, or None. Booleans are not numbers here."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


@dataclass(frozen=True)
class Selection:
    """Which records a report looks at. Rehearsal records are left out unless asked for."""

    include_rehearsal: bool = False
    labels: Mapping[str, str] = field(default_factory=dict)

    def accepts_item(self, item: Item) -> bool:
        if item.rehearsal and not self.include_rehearsal:
            return False
        return all(item.labels.get(key) == value for key, value in self.labels.items())

    def accepts_batch(self, batch: Batch) -> bool:
        return self.include_rehearsal or not batch.rehearsal


def select(records: Records, selection: Selection) -> Records:
    items = tuple(i for i in records.items if selection.accepts_item(i))
    batches = tuple(b for b in records.batches if selection.accepts_batch(b))
    return Records(items, batches, records.warnings, records.discarded)


def _read_json_files(root: Path, pattern: str, warnings: list[str]) -> list[tuple[str, Any]]:
    found: list[tuple[str, Any]] = []
    for path in sorted(root.glob(pattern)):
        name = path.relative_to(root).as_posix()
        if not path.resolve().is_relative_to(root.resolve()):
            warnings.append(f"{name}: leads outside the records folder, ignored")
            continue
        try:
            found.append((name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError, RecursionError) as error:
            warnings.append(f"{name}: unreadable ({type(error).__name__})")
    return found


def _as_stays(raw: Any) -> Any:
    """Turn the moves of `engine.state` into stays: an item is in `source` from the move before until this one.

    LIMIT: the state does not record when a request was created, so the first stay is unknown and left out.
    """
    if not isinstance(raw, list) or not all(isinstance(item, dict) and "source" in item for item in raw):
        return raw
    pairs = zip(raw, raw[1:], strict=False)
    return [
        {"stage": move["source"], "start": before.get("at"), "end": move.get("at"), "outcome": move.get("to")}
        for before, move in pairs
    ]


def _clean_history(raw: Any) -> tuple[tuple[Transition, ...], int]:
    """Keep valid stays, one per (stage, start); an invalid clock reading is counted, not trusted."""
    valid: list[Transition] = []
    dropped = 0
    for entry in raw if isinstance(raw, list) else []:
        transition = _transition(entry)
        if transition is None:
            dropped += 1
        else:
            valid.append(transition)
    seen: set[tuple[str, float]] = set()
    kept: list[Transition] = []
    for transition in sorted(valid, key=_chronology):
        if (transition.stage, transition.start) not in seen:
            seen.add((transition.stage, transition.start))
            kept.append(transition)
    return tuple(kept), dropped


def _chronology(transition: Transition) -> tuple[float, float, str, str]:
    """Order stays by time, then by every other field, so the input order never changes the result."""
    return transition.start, transition.end, transition.stage, transition.outcome or ""


def _transition(entry: Any) -> Transition | None:
    if not isinstance(entry, dict):
        return None
    start, end = number(entry.get("start")), number(entry.get("end"))
    if start is None or end is None or start <= 0 or end < start:
        return None
    outcome = entry.get("outcome")
    return Transition(str(entry.get("stage", "")), start, end, outcome if isinstance(outcome, str) else None)


def _labels(raw: Any) -> Mapping[str, str]:
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


def _ids(raw: Any) -> tuple[str, ...]:
    entries = raw if isinstance(raw, list) else []
    return tuple(item["id"] for item in entries if isinstance(item, dict) and isinstance(item.get("id"), str))


def _timings(raw: Any) -> Mapping[str, float]:
    pairs = ((str(key), number(value)) for key, value in raw.items()) if isinstance(raw, dict) else ()
    return {key: value for key, value in pairs if value is not None and value >= 0}

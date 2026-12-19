"""Spots an agent that keeps hitting the same rule: pure counting over denial records."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

TaskRule = tuple[str, str]


def count_recent(records: Iterable[Mapping[str, Any]], window_seconds: int, now: float) -> Counter[TaskRule]:
    """Count real denials per (task, rule) inside the window; simulated ones and records without a task are ignored."""
    counts: Counter[TaskRule] = Counter()
    for record in records:
        task, rule, stamp = record.get("task"), record.get("rule"), record.get("ts")
        if record.get("simulated") or not task or not rule or not isinstance(stamp, int | float):
            continue
        # A clock set back leaves records in the future: one far ahead is no more recent than one far behind.
        if abs(now - stamp) <= window_seconds:
            counts[(str(task), str(rule))] += 1
    return counts


def is_insistent(counts: Mapping[TaskRule, int], task: str, rule: str, threshold: int) -> bool:
    """Tell whether one more denial of `rule` for `task` reaches `threshold` in the window."""
    return counts.get((task, rule), 0) + 1 >= threshold

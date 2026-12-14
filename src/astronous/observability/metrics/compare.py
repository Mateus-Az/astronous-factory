"""Compares finished items before and after a change, and says nothing unless the data supports it."""

from collections.abc import Sequence
from typing import Any

from astronous.observability.metrics.model import SECONDS_PER_HOUR, Cycle, Item
from astronous.observability.metrics.settings import Settings
from astronous.observability.metrics.stats import spread
from astronous.observability.metrics.timeline import came_back

MIN_SAMPLES_FOR_DELTAS = 3
DELTA_KEYS = (("p50_minutes", "p50"), ("p75_minutes", "p75"), ("p90_minutes", "p90"))


def compare(finished: Sequence[tuple[Item, Cycle]], settings: Settings, cut: float) -> dict[str, Any]:
    """Split by finishing time at `cut`. The verdict needs `min_samples` on both sides and a median
    shift larger than half the earlier side's interquartile range; otherwise it is `inconclusive`."""
    before = _side([f for f in finished if f[1].end < cut], settings)
    after = _side([f for f in finished if f[1].end >= cut], settings)
    smaller = min(before["n"], after["n"])
    return {
        "before": before,
        "after": after,
        "deltas": _deltas(before, after)
        if smaller >= MIN_SAMPLES_FOR_DELTAS
        else dict.fromkeys(_delta_names(), None),
        "insufficient_sample": smaller < MIN_SAMPLES_FOR_DELTAS,
        "verdict": _verdict(before, after, smaller, settings.min_samples),
    }


def _side(finished: Sequence[tuple[Item, Cycle]], settings: Settings) -> dict[str, Any]:
    side = spread([cycle.minutes for _, cycle in finished], settings.min_samples)
    if not finished:
        return {**side, "rework_pct": None, "throughput_per_hour": None}
    ends = [cycle.end for _, cycle in finished]
    hours = max(1.0, (max(ends) - min(ends)) / SECONDS_PER_HOUR)
    returned = sum(came_back(item, settings) for item, _ in finished)
    side["rework_pct"] = round(100 * returned / len(finished), 1)
    side["throughput_per_hour"] = round(len(finished) / hours, 2)
    return side


def _delta_names() -> list[str]:
    return [name for name, _ in DELTA_KEYS] + ["rework_pp", "throughput_per_hour"]


def _deltas(before: dict[str, Any], after: dict[str, Any]) -> dict[str, float]:
    deltas = {name: round(after[key] - before[key], 1) for name, key in DELTA_KEYS}
    deltas["rework_pp"] = round(after["rework_pct"] - before["rework_pct"], 1)
    deltas["throughput_per_hour"] = round(after["throughput_per_hour"] - before["throughput_per_hour"], 2)
    return deltas


def _verdict(before: dict[str, Any], after: dict[str, Any], smaller: int, min_samples: int) -> str:
    if smaller < min_samples:
        return "inconclusive"
    shift = after["p50"] - before["p50"]
    if abs(shift) <= (before["p75"] - before["p25"]) / 2:
        return "inconclusive"
    return "improved" if shift < 0 else "worsened"

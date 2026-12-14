"""Percentiles and the spread block every report uses. Pure arithmetic."""

import math
from collections.abc import Iterable, Sequence
from typing import Any

SPREAD_PERCENTILES = (25, 50, 75, 90)


def percentile(ordered: Sequence[float], q: float) -> float:
    """Return the q-th percentile (0..100) of an ascending, non-empty sequence, by linear interpolation."""
    position = (len(ordered) - 1) * q / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def median(values: Iterable[float]) -> float | None:
    ordered = sorted(values)
    return percentile(ordered, 50) if ordered else None


def spread(values: Iterable[float], min_samples: int) -> dict[str, Any]:
    """Summarize minutes. No data is `no_data`, never zero; a small sample says so and shows the raw values."""
    ordered = sorted(values)
    if not ordered:
        return {"n": 0, "no_data": True}
    result: dict[str, Any] = {"n": len(ordered)}
    result.update({f"p{q}": round(percentile(ordered, q), 1) for q in SPREAD_PERCENTILES})
    if len(ordered) < min_samples:
        result["small_sample"] = True
        result["raw"] = [round(value, 1) for value in ordered]
    return result

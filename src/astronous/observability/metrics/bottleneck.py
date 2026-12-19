"""Finds the stage where items are stuck now, including items that have not left it yet."""

from collections.abc import Mapping, Sequence
from typing import Any

from astronous.observability.metrics.stats import percentile


def rank_stages(
    open_ages: Mapping[str, Sequence[float]],
    history: Mapping[str, Sequence[float]],
    recent: Mapping[str, Sequence[float]],
    min_samples: int,
) -> list[dict[str, Any]]:
    """Rank stages that hold items, worst first. All values are minutes.

    The index is the time items have already spent beyond the stage's usual duration, raised when the
    stage got slower recently. Open items count: a stage that traps work finishes nothing, so a
    ranking based only on finished stays would be blind exactly when it matters.
    """
    ranking = [
        _entry(stage, ages, history.get(stage, ()), recent.get(stage, ()), min_samples)
        for stage, ages in open_ages.items()
        if ages
    ]
    return sorted(ranking, key=lambda entry: (-entry["index"], entry["stage"]))


def worst(ranking: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the top stage, or None when no stage is beyond its usual duration."""
    return ranking[0] if ranking and ranking[0]["index"] > 0 else None


def _entry(
    stage: str, ages: Sequence[float], history: Sequence[float], recent: Sequence[float], min_samples: int
) -> dict[str, Any]:
    has_baseline = len(history) >= min_samples
    usual = percentile(sorted(history), 50) if has_baseline else 0.0
    slowdown = _slowdown(recent, usual, min_samples)
    excess = sum(max(0.0, age - usual) for age in ages)
    return {
        "stage": stage,
        "index": round(excess * slowdown, 1),
        "items_held": len(ages),
        "accumulated_wait_minutes": round(sum(ages), 1),
        "no_baseline": not has_baseline,
        "reason": _reason(len(ages), sum(ages), usual, slowdown, has_baseline),
    }


def _slowdown(recent: Sequence[float], usual: float, min_samples: int) -> float:
    if len(recent) < min_samples or not usual:
        return 1.0
    return max(1.0, percentile(sorted(recent), 75) / usual)


def _reason(held: int, total: float, usual: float, slowdown: float, has_baseline: bool) -> str:
    text = f"{held} item(s) waiting {round(total)} min in total, usual for the stage {round(usual)} min"
    if slowdown > 1:
        text += f", recent p75 is {slowdown:.1f}x the usual"
    return text if has_baseline else text + " (no baseline: fewer samples than the minimum)"

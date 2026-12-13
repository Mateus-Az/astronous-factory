"""Lists the items that took, or are taking, much longer than the rest."""

from collections.abc import Mapping, Sequence
from typing import Any

from astronous.observability.metrics.model import SECONDS_PER_MINUTE, Cycle, Item
from astronous.observability.metrics.stats import percentile

LONG_CYCLE_FACTOR = 2.0
FEW_CYCLES = 4
STUCK_PERCENTILE = 90


def slow_cycles(finished: Sequence[tuple[Item, Cycle]], limit: int) -> list[dict[str, Any]]:
    """Return finished items whose cycle is above p75, or above twice the median when there are few."""
    minutes = sorted(cycle.minutes for _, cycle in finished)
    if not minutes:
        return []
    threshold = (
        percentile(minutes, 75) if len(minutes) >= FEW_CYCLES else LONG_CYCLE_FACTOR * percentile(minutes, 50)
    )
    slow: list[dict[str, Any]] = [
        {"id": item.id, "kind": "cycle", "minutes": round(cycle.minutes), "round": item.round}
        for item, cycle in finished
        if cycle.minutes > threshold
    ]
    return sorted(slow, key=lambda entry: (-entry["minutes"], entry["id"]))[:limit]


def stuck_items(
    items: Sequence[Item], history: Mapping[str, Sequence[float]], now: float, min_samples: int
) -> list[dict[str, Any]]:
    """Return open items that have stayed in a stage longer than p90 of finished stays there."""
    stuck: list[dict[str, Any]] = []
    limits = {
        stage: percentile(sorted(stays), STUCK_PERCENTILE)
        for stage, stays in history.items()
        if len(stays) >= min_samples
    }
    for item in items:
        if item.stage not in limits or item.since is None or item.since > now:
            continue
        waited = (now - item.since) / SECONDS_PER_MINUTE
        if waited > limits[item.stage]:
            stuck.append({"id": item.id, "kind": "stuck", "stage": item.stage, "minutes": round(waited)})
    return sorted(stuck, key=lambda entry: (-entry["minutes"], entry["id"]))

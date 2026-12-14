"""Forecasts the time to finish from what finished items actually went through, as an interval."""

import heapq
import random
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from astronous.observability.metrics.model import SECONDS_PER_MINUTE, Cycle, Item, MetricsError
from astronous.observability.metrics.settings import Settings
from astronous.observability.metrics.stats import percentile
from astronous.observability.metrics.timeline import finished_cycle

Finished = Sequence[tuple[Item, Cycle]]


@dataclass(frozen=True)
class ForecastQuery:
    """Ask for exactly one of: an item, a stage, or a queue of `queue_size` items.

    `label_value` narrows the history to items with the same value of the `forecast_label` setting.
    """

    item_id: str | None = None
    stage: str | None = None
    queue_size: int | None = None
    slots: int | None = None
    label_value: str | None = None

    def __post_init__(self) -> None:
        asked = [x for x in (self.item_id, self.stage, self.queue_size) if x is not None]
        if len(asked) != 1:
            raise MetricsError("ask for exactly one of: an item id, a stage, or a queue size")
        if self.queue_size is not None and self.queue_size < 1:
            raise MetricsError("the queue size must be at least 1")
        if self.slots is not None and self.slots < 1:
            raise MetricsError("the number of slots must be at least 1")


def forecast(
    items: Sequence[Item], settings: Settings, now: float, query: ForecastQuery, rng: random.Random
) -> dict[str, Any]:
    """Return an interval in minutes with the number of samples and a confidence.

    Without samples every bound is None: the forecast never invents a number.
    """
    finished = [(i, c) for i in items if (c := finished_cycle(i, settings))]
    if query.queue_size is not None:
        return _queue(items, finished, settings, query, rng)
    if query.item_id is None:
        return _from_stage(finished, settings, query.stage or "", query.label_value, 0.0)
    item = next((i for i in items if i.id == query.item_id), None)
    if item is None:
        return _result(settings, [], target=query.item_id, note="no item has this id")
    if item.stage == settings.done_stage:
        return _already_done(settings, item)
    waited = (now - item.since) / SECONDS_PER_MINUTE if item.since is not None and item.since <= now else 0.0
    label = query.label_value or item.labels.get(settings.forecast_label)
    return _from_stage(finished, settings, item.stage, label, waited, target=item.id)


def confidence(samples: int, settings: Settings) -> str:
    if samples >= settings.high_confidence_samples:
        return "high"
    if samples >= settings.min_samples:
        return "medium"
    return "low" if samples >= 1 else "no_data"


def _from_stage(
    finished: Finished,
    settings: Settings,
    stage: str,
    label: str | None,
    waited: float,
    target: str | None = None,
) -> dict[str, Any]:
    notes: list[str] = []
    samples = _remaining(finished, settings, stage, label)
    if label is not None and len(samples) < settings.min_samples:
        notes.append(f"only {len(samples)} case(s) with {settings.forecast_label} {label}: used all of them")
        samples = _remaining(finished, settings, stage, None)
    conditioned = [x - waited for x in samples if x >= waited]
    if waited and len(conditioned) >= settings.min_samples:
        samples = conditioned
        notes.append(f"counted from {round(waited)} min already spent in the stage")
    elif waited:
        notes.append(f"{round(waited)} min in the stage is beyond most past cases: likely an underestimate")
    return _result(settings, samples, target=target, stage=stage, note="; ".join(notes))


def _remaining(finished: Finished, settings: Settings, stage: str, label: str | None) -> list[float]:
    """Minutes from first entering `stage` to finishing, for finished items that went through it."""
    remaining = []
    for item, cycle in finished:
        if label is not None and item.labels.get(settings.forecast_label) != label:
            continue
        entries = [t.start for t in item.transitions if t.stage == stage]
        if entries and cycle.end >= min(entries):
            remaining.append((cycle.end - min(entries)) / SECONDS_PER_MINUTE)
    return remaining


def _queue(
    items: Sequence[Item], finished: Finished, settings: Settings, query: ForecastQuery, rng: random.Random
) -> dict[str, Any]:
    cycles = sorted(cycle.minutes for item, cycle in finished if _matches(item, settings, query.label_value))
    slots = query.slots or max(1, sum(1 for i in items if i.stage == settings.start_stage))
    totals = _simulate(cycles, query.queue_size or 0, slots, settings.simulation_rounds, rng)
    note = f"simulated {len(totals)} draws over {len(cycles)} real cycles"
    return _result(
        settings,
        totals,
        samples=len(cycles),
        target=f"queue of {query.queue_size}, {slots} slot(s)",
        note=note,
    )


def _simulate(cycles: Sequence[float], size: int, slots: int, rounds: int, rng: random.Random) -> list[float]:
    """Time to finish `size` items on `slots` workers, each item taking a random real cycle."""
    if not cycles:
        return []
    totals = []
    for _ in range(rounds):
        free_at = [0.0] * slots
        for _ in range(size):
            heapq.heapreplace(free_at, free_at[0] + rng.choice(cycles))
        totals.append(max(free_at))
    return totals


def _matches(item: Item, settings: Settings, label: str | None) -> bool:
    return label is None or item.labels.get(settings.forecast_label) == label


def _already_done(settings: Settings, item: Item) -> dict[str, Any]:
    interval = {_key(q): 0 for q in settings.forecast_percentiles}
    return {
        "target": item.id,
        "stage": item.stage,
        **interval,
        "samples": 0,
        "confidence": "high",
        "note": "already done",
    }


def _result(
    settings: Settings,
    values: Sequence[float],
    samples: int | None = None,
    target: str | None = None,
    stage: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    ordered = sorted(values)
    count = len(ordered) if samples is None else samples
    interval = {
        _key(q): round(percentile(ordered, q)) if ordered else None for q in settings.forecast_percentiles
    }
    return {
        "target": target,
        "stage": stage,
        **interval,
        "samples": count,
        "confidence": confidence(count, settings),
        "note": note or "interval from real finished cases",
    }


def _key(q: float) -> str:
    return f"p{q:g}_minutes"

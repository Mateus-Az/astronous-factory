"""Builds the summary document: where time goes, quality, the current bottleneck and outliers."""

import math
from collections.abc import Sequence
from typing import Any

from astronous.observability.metrics.bottleneck import rank_stages, worst
from astronous.observability.metrics.model import (
    SECONDS_PER_HOUR,
    SECONDS_PER_MINUTE,
    Cycle,
    Item,
    MetricsError,
    Records,
)
from astronous.observability.metrics.outliers import slow_cycles, stuck_items
from astronous.observability.metrics.settings import Settings
from astronous.observability.metrics.stats import median, spread
from astronous.observability.metrics.timeline import TIME_KINDS, came_back, finished_cycle, time_split

SPLIT_TENTHS = 1000
Finished = Sequence[tuple[Item, Cycle]]
StageMinutes = dict[str, list[float]]


def build_summary(
    records: Records, settings: Settings, now: float, window_hours: float | None
) -> dict[str, Any]:
    """Summarize `records` as of `now`. `window_hours=None` uses everything.

    Failed and returned items stay in every rate: leaving them out would make the factory look faster.
    """
    if window_hours is not None and not (math.isfinite(window_hours) and window_hours > 0):
        raise MetricsError(f"the window must be a number of hours above 0, got {window_hours}")
    cutoff = now - window_hours * SECONDS_PER_HOUR if window_hours else 0.0
    items = records.items
    finished = [(i, c) for i in items if (c := finished_cycle(i, settings)) and c.end >= cutoff]
    history = _stage_minutes(items, settings, cutoff)
    recent = _stage_minutes(items, settings, now - settings.recent_hours * SECONDS_PER_HOUR)
    ages = _open_ages(items, settings, now)
    ranking = rank_stages(ages, history, recent, settings.min_samples)
    return {
        "generated_at": int(now),
        "window_hours": window_hours if window_hours else "all",
        "cycle_minutes": spread([c.minutes for _, c in finished], settings.min_samples),
        "time_split_pct": _time_split_pct(finished, settings),
        "by_stage": _by_stage(history, ages, settings),
        "integration_wait_minutes": spread(
            _integration_waits(records, cutoff, settings), settings.min_samples
        ),
        "incomplete": sum(1 for i in items if not i.transitions),
        "batches": _batches(records, cutoff, settings),
        "quality": _quality(records, finished, (_span_hours(finished, now, window_hours), cutoff), settings),
        "bottleneck": worst(ranking),
        "bottleneck_ranking": ranking,
        "outliers": slow_cycles(finished, settings.max_outliers)
        + stuck_items(items, history, now, settings.min_samples),
        "discarded": records.discarded,
        "warnings": list(records.warnings),
    }


def _stage_minutes(items: Sequence[Item], settings: Settings, since: float) -> StageMinutes:
    """Minutes of every finished stay that ended at or after `since`, per known stage."""
    minutes: StageMinutes = {stage: [] for stage in settings.stages}
    for item in items:
        for t in item.transitions:
            if t.stage in minutes and t.end >= since:
                minutes[t.stage].append((t.end - t.start) / SECONDS_PER_MINUTE)
    return minutes


def _open_ages(items: Sequence[Item], settings: Settings, now: float) -> StageMinutes:
    ages: StageMinutes = {stage: [] for stage in settings.stages}
    for item in items:
        if item.stage in ages and item.since is not None and item.since <= now:
            ages[item.stage].append((now - item.since) / SECONDS_PER_MINUTE)
    return ages


def _by_stage(history: StageMinutes, ages: StageMinutes, settings: Settings) -> dict[str, Any]:
    table = {}
    for stage in settings.stages:
        if history[stage] or ages[stage]:
            table[stage] = {
                **spread(history[stage], settings.min_samples),
                "total_minutes": round(sum(history[stage]), 1),
                "open_count": len(ages[stage]),
                "oldest_open_minutes": round(max(ages[stage], default=0.0), 1),
            }
    return table


def _time_split_pct(finished: Finished, settings: Settings) -> dict[str, float]:
    """Percent of finished cycles' time per kind, in tenths, by largest remainder so no share is negative and the sum is 100."""
    totals = dict.fromkeys(TIME_KINDS, 0.0)
    for item, cycle in finished:
        for kind, minutes in time_split(item, cycle, settings).items():
            totals[kind] += minutes
    whole = sum(totals.values())
    if not whole:
        return {}
    exact = {kind: SPLIT_TENTHS * minutes / whole for kind, minutes in totals.items()}
    tenths = {kind: math.floor(value) for kind, value in exact.items()}
    by_fraction = sorted(TIME_KINDS, key=lambda kind: (tenths[kind] - exact[kind], TIME_KINDS.index(kind)))
    for kind in by_fraction[: SPLIT_TENTHS - sum(tenths.values())]:
        tenths[kind] += 1
    return {kind: tenths[kind] / 10 for kind in TIME_KINDS}


def _integration_waits(records: Records, cutoff: float, settings: Settings) -> list[float]:
    """Minutes from an item's delivery to the batch that confirms it integrated; unconfirmed items never count."""
    delivered = {i.id: i.delivered_at for i in records.items if i.delivered_at is not None}
    waits = []
    for batch in _batches_since(records, cutoff):
        if batch.state != settings.integrated_batch_state or batch.time is None:
            continue
        waits += [
            (batch.time - delivered[i]) / SECONDS_PER_MINUTE
            for i in batch.item_ids
            if i in delivered and batch.time >= delivered[i]
        ]
    return waits


def _batches_since(records: Records, cutoff: float) -> list[Any]:
    return [b for b in records.batches if b.time is None or b.time >= cutoff]


def _batches(records: Records, cutoff: float, settings: Settings) -> dict[str, Any]:
    batches = _batches_since(records, cutoff)
    timings = {
        key: median(b.timings[key] / SECONDS_PER_MINUTE for b in batches if key in b.timings)
        for key in settings.batch_timings
    }
    return {
        "count": len(batches),
        "median_items": median(len(b.item_ids) for b in batches),
        "timing_p50_minutes": {key: None if v is None else round(v, 1) for key, v in timings.items()},
    }


def _quality(
    records: Records, finished: Finished, span: tuple[float, float], settings: Settings
) -> dict[str, Any]:
    """`span` is the hours the report covers and the moment its window starts."""
    hours, cutoff = span
    decided = [i for i in records.items if i.stage == settings.done_stage or came_back(i, settings)]
    returned = sum(came_back(i, settings) for i in decided)
    first_try = sum(i.stage == settings.done_stage and not came_back(i, settings) for i in decided)
    return {
        "first_pass_pct": _pct(first_try, len(decided)),
        "rework_pct": _pct(returned, len(decided)),
        "mean_rounds": round(sum(i.round for i in decided) / len(decided), 2) if decided else None,
        "rejected_from_batch_pct": _rejected_pct(_batches_since(records, cutoff)),
        "throughput_per_hour": round(len(finished) / hours, 2),
        "build_minutes_per_delivery": _build_cost(records.items, settings),
    }


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _rejected_pct(batches: Sequence[Any]) -> float | None:
    accepted = sum(len(b.item_ids) for b in batches)
    rejected = sum(b.rejected_count for b in batches)
    return _pct(rejected, accepted + rejected)


def _span_hours(finished: Finished, now: float, window_hours: float | None) -> float:
    if window_hours:
        return window_hours
    return max(1.0, (now - min((c.start for _, c in finished), default=now)) / SECONDS_PER_HOUR)


def _build_cost(items: Sequence[Item], settings: Settings) -> float | None:
    """Minutes spent in the start stage by every item, retries and failures included, per delivered item."""
    delivered = sum(1 for i in items if i.transitions and i.stage == settings.done_stage)
    if not delivered:
        return None
    spent = sum(t.end - t.start for i in items for t in i.transitions if t.stage == settings.start_stage)
    return round(spent / SECONDS_PER_MINUTE / delivered, 1)

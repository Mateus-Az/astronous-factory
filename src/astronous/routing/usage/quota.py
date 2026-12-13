"""Quota readings over time: clean series, pace of use, and the share of quota each run used.

Pure: readings come in as values. Reading them from logs is `sources`; storing them is `store`.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from itertools import groupby, pairwise

from astronous.routing.usage.model import Reading, Run
from astronous.routing.usage.settings import QuotaRules

_CYCLE_TOLERANCE_SECONDS = 3600
_FALL_THAT_MEANS_RENEWAL_PCT = 10
_MIN_PERIOD_SECONDS = 1800


def same_cycle(first: Reading, second: Reading) -> bool:
    """Two readings belong to one quota cycle when they announce the same renewal moment."""
    return abs((first.resets_at or 0) - (second.resets_at or 0)) <= _CYCLE_TOLERANCE_SECONDS


def thin(readings: Iterable[Reading]) -> list[Reading]:
    """Drop repeated readings: of each stretch with the same percentage keep the first and last."""
    ordered = sorted(
        readings, key=lambda item: (item.provider, item.account, item.window, item.read_at, item.used_pct)
    )
    kept: list[Reading] = []
    for _, group in groupby(ordered, key=lambda item: item.key[:3]):
        series = list(group)
        kept += [item for index, item in enumerate(series) if not _is_repeat(series, index)]
    return kept


def _is_repeat(series: list[Reading], index: int) -> bool:
    if index in (0, len(series) - 1):
        return False
    return series[index - 1].used_pct == series[index].used_pct == series[index + 1].used_pct


def merge_readings(
    stored: Iterable[Reading], collected: Iterable[Reading], keep_after: float
) -> list[Reading]:
    """Join readings without duplicates, forget the old ones and thin the result."""
    merged = {reading.key: reading for reading in (*stored, *collected)}
    return thin(reading for reading in merged.values() if reading.read_at >= keep_after)


def monotonic(series: Iterable[Reading]) -> list[Reading]:
    """Keep what never goes down. Parallel sessions report out of order by a point or two.

    A fall of more than 10 points is a renewal, and the series starts again there.
    """
    kept: list[Reading] = []
    for reading in sorted(series, key=lambda item: (item.read_at, item.used_pct)):
        if kept and reading.used_pct < kept[-1].used_pct - _FALL_THAT_MEANS_RENEWAL_PCT:
            kept = []
        if not kept or reading.used_pct >= kept[-1].used_pct:
            kept.append(reading)
    return kept


def pace(series: list[Reading], now: float, rules: QuotaRules) -> tuple[float | None, str | None]:
    """Return (percent per hour, where it came from) for the newest reading of `series`.

    The recent series of the current cycle wins; without one, the average since the window opened.
    """
    latest = series[-1]
    horizon = latest.read_at - rules.series_hours * 3600
    recent = monotonic([item for item in series if item.read_at >= horizon and same_cycle(item, latest)])
    if len(recent) >= 2 and recent[-1].used_pct > recent[0].used_pct:
        seconds = recent[-1].read_at - recent[0].read_at
        if seconds >= rules.min_series_minutes * 60:
            return (recent[-1].used_pct - recent[0].used_pct) / (seconds / 3600), "series"
    length = rules.window_hours.get(latest.window)
    if length and latest.resets_at and latest.used_pct > 0:
        elapsed = now - (latest.resets_at - length * 3600)
        if elapsed > _MIN_PERIOD_SECONDS:
            return latest.used_pct / (elapsed / 3600), "period_average"
    return None, None


def attribute(runs: Iterable[Run], readings: Iterable[Reading], window: str) -> list[Run]:
    """Set each run's quota share (approximate).

    The rise between two consecutive readings of an account is split among the runs of that account
    that were active in between, in proportion to their fresh tokens.
    """
    runs = list(runs)
    by_account: dict[tuple[str, str], list[Run]] = defaultdict(list)
    for run in runs:
        by_account[(run.provider, run.account)].append(run)
    series: dict[tuple[str, str], list[Reading]] = defaultdict(list)
    for reading in readings:
        if reading.window == window:
            series[(reading.provider, reading.account)].append(reading)
    gains: dict[tuple[str, str, str, str | None], float] = defaultdict(float)
    for account, account_readings in series.items():
        for before, after in pairwise(monotonic(account_readings)):
            _share_rise(gains, by_account.get(account, []), before, after)
    return [replace(run, quota_delta_pct=gains.get(run.key, run.quota_delta_pct)) for run in runs]


def _share_rise(
    gains: dict[tuple[str, str, str, str | None], float], runs: list[Run], before: Reading, after: Reading
) -> None:
    rise = after.used_pct - before.used_pct
    if rise <= 0 or not same_cycle(before, after):
        return
    active = [run for run in runs if run.start < after.read_at and run.end >= before.read_at]
    weights = {run.key: run.tokens.fresh + 1 for run in active}
    total = sum(weights.values())
    for run in active:
        gains[run.key] += rise * weights[run.key] / total

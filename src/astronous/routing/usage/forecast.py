"""Forecasts when each quota window reaches its ceiling, and which account to use first.

Pure: the clock, the readings and the rules are arguments, so the same facts always give the same answer.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from math import inf
from typing import Any

from astronous.routing.usage.model import Reading, Run
from astronous.routing.usage.quota import pace
from astronous.routing.usage.settings import QuotaRules
from astronous.routing.usage.stats import median, upper_quartile

ORDERABLE = ("ok", "watch", "unknown")


@dataclass(frozen=True)
class AccountForecast:
    """One account in one quota window. `None` means not measured, never zero."""

    provider: str
    account: str
    window: str
    ceiling_pct: float
    status: str
    """`ok`, `watch` (reaches the ceiling before renewal), `critical` (soon, or few runs left),
    `exhausted` (at the ceiling), or `unknown` (no reading, no pace, or renewed since the last reading)."""
    used_pct: float | None = None
    resets_at: float | None = None
    read_at: float | None = None
    age_seconds: int | None = None
    renewed_since_read: bool = False
    pace_pct_per_hour: float | None = None
    pace_source: str | None = None
    allowed_pace_pct_per_hour: float | None = None
    """The pace that would use exactly the headroom by the renewal."""
    hours_to_ceiling: float | None = None
    """Counted from now, not from the reading, like `hours_to_renewal`; zero once that moment passed."""
    hours_to_renewal: float | None = None
    run_pct_p50: float | None = None
    run_pct_p75: float | None = None
    runs_left_p50: int | None = None
    runs_left_p75: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def forecast(
    readings: Iterable[Reading],
    runs: Iterable[Run],
    rules: QuotaRules,
    now: float,
) -> list[AccountForecast]:
    """Forecast every account that has readings, plus the `expected` ones that have none."""
    series: dict[tuple[str, str, str], list[Reading]] = defaultdict(list)
    for provider, account in (item.split(":", 1) for item in rules.expected):
        series.setdefault((provider, account, rules.main_window), [])
    for reading in readings:
        series[(reading.provider, reading.account, reading.window)].append(reading)
    shares = _run_shares(runs)
    return [
        _forecast_one(
            key,
            sorted(items, key=lambda item: (item.read_at, item.used_pct)),
            shares.get(key[:2], []),
            rules,
            now,
        )
        for key, items in sorted(series.items())
    ]


def use_order(forecasts: Sequence[AccountForecast], rules: QuotaRules) -> list[dict[str, str]]:
    """List the accounts to use, best first, for the main window.

    Roomy accounts come first, the one that renews soonest at the head, because its leftover is lost
    at renewal. Accounts with little room follow, then accounts that are unknown. Accounts that are
    critical or exhausted in any window, not only the main one, are left out.
    """
    blocked = {(item.provider, item.account) for item in forecasts if item.status not in ORDERABLE}
    eligible = [
        item
        for item in forecasts
        if item.window == rules.main_window and (item.provider, item.account) not in blocked
    ]
    ranked = sorted(eligible, key=lambda item: (_order_key(item, rules), item.provider, item.account))
    return [{"provider": item.provider, "account": item.account} for item in ranked]


def _run_shares(runs: Iterable[Run]) -> dict[tuple[str, str], list[float]]:
    shares: dict[tuple[str, str], list[float]] = defaultdict(list)
    for run in runs:
        if run.quota_delta_pct:
            shares[(run.provider, run.account)].append(run.quota_delta_pct)
    return shares


def _forecast_one(
    key: tuple[str, str, str], series: list[Reading], shares: list[float], rules: QuotaRules, now: float
) -> AccountForecast:
    provider, account, window = key
    ceiling = rules.ceiling(provider, account)
    if not series:
        return AccountForecast(provider, account, window, ceiling, "unknown", error="no quota reading")
    latest = series[-1]
    base = AccountForecast(
        provider,
        account,
        window,
        ceiling,
        "unknown",
        used_pct=latest.used_pct,
        resets_at=latest.resets_at,
        read_at=latest.read_at,
        age_seconds=max(0, int(now - latest.read_at)),
    )
    if latest.resets_at and latest.resets_at <= now:
        return replace(base, renewed_since_read=True)  # the old reading no longer says how much is used
    return _with_prediction(base, series, shares, rules, now)


def _with_prediction(
    base: AccountForecast, series: list[Reading], shares: list[float], rules: QuotaRules, now: float
) -> AccountForecast:
    latest = series[-1]
    headroom = max(0.0, base.ceiling_pct - latest.used_pct)
    raw_renewal = (latest.resets_at - now) / 3600 if latest.resets_at else None
    hours_to_renewal = None if raw_renewal is None else round(raw_renewal, 1)
    speed, source = pace(series, rules)
    age_hours = max(0.0, now - latest.read_at) / 3600
    raw_ceiling = max(0.0, headroom / speed - age_hours) if speed else None
    p50, p75 = median(shares), upper_quartile(shares)
    prediction = replace(
        base,
        hours_to_renewal=hours_to_renewal,
        pace_pct_per_hour=speed and round(speed, 3),
        pace_source=source,
        allowed_pace_pct_per_hour=_allowed_pace(headroom, hours_to_renewal),
        hours_to_ceiling=round(raw_ceiling, 2) if raw_ceiling is not None else None,
        run_pct_p50=p50,
        run_pct_p75=p75,
        runs_left_p50=int(headroom // p50) if p50 else None,
        runs_left_p75=int(headroom // p75) if p75 else None,
    )
    return replace(prediction, status=_status(prediction, rules, (raw_ceiling, raw_renewal)))


def _allowed_pace(headroom: float, hours_to_renewal: float | None) -> float | None:
    if not hours_to_renewal or hours_to_renewal <= 0:
        return None
    return round(headroom / hours_to_renewal, 3)


def _status(item: AccountForecast, rules: QuotaRules, hours: tuple[float | None, float | None]) -> str:
    """`hours` holds the unrounded hours to the ceiling and to the renewal: rounding must not hide a close call."""
    to_ceiling, to_renewal = hours
    if item.used_pct is not None and item.used_pct >= item.ceiling_pct:
        return "exhausted"
    if to_ceiling is None:
        return "unknown"
    if to_renewal is not None and to_ceiling >= to_renewal:
        return "ok"
    few_runs = item.runs_left_p50 is not None and item.runs_left_p50 < rules.critical_runs
    return "critical" if to_ceiling < rules.critical_hours or few_runs else "watch"


def _order_key(item: AccountForecast, rules: QuotaRules) -> tuple[int, float, float]:
    if item.used_pct is None or item.renewed_since_read:
        return (2, 0.0, 0.0)
    headroom = item.ceiling_pct - item.used_pct
    if headroom >= rules.min_useful_margin_pct:
        return (0, item.hours_to_renewal if item.hours_to_renewal is not None else inf, item.used_pct)
    return (1, -headroom, item.used_pct)

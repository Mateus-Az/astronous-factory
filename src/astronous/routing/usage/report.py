"""Totals by task, model, account and kind, and the estimate of what a new run will cost.

Pure: runs in, plain dictionaries out.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from astronous.routing.usage.model import UNTRACKED, Run, Tokens
from astronous.routing.usage.stats import median, upper_quartile

HIGH_CONFIDENCE_RUNS = 8
MEDIUM_CONFIDENCE_RUNS = 3


def summarize(runs: Iterable[Run], now: float, days: float) -> dict[str, Any]:
    """Group runs, largest first by fresh tokens.

    `coverage_pct` is the share of fresh tokens that belong to a real task; None when nothing was measured.
    """
    runs = list(runs)
    fresh = sum(run.tokens.fresh for run in runs)
    tracked = sum(run.tokens.fresh for run in runs if run.task != UNTRACKED)
    return {
        "generated_at": int(now),
        "window_days": days,
        "coverage_pct": round(100 * tracked / fresh, 1) if fresh else None,
        "by_task": _group(runs, lambda run: run.task),
        "by_model": _group(runs, lambda run: f"{run.model}|{run.effort or '?'}"),
        "by_account": _group(runs, lambda run: f"{run.provider}:{run.account}"),
        "by_kind": _group(runs, lambda run: run.kind),
        "totals": _group(runs, lambda run: "all").get("all"),
    }


def estimate(runs: Iterable[Run], headroom_pct: float | None, **filters: str | None) -> dict[str, Any]:
    """Estimate a run from similar past ones.

    Args:
        headroom_pct: What is left below the ceiling, or None when the quota was never read.
        filters: provider, account, model, effort, kind. A filter of None matches anything.
    """
    similar = [
        run for run in runs if all(want in (None, getattr(run, name)) for name, want in filters.items())
    ]
    shares = [run.quota_delta_pct for run in similar if run.quota_delta_pct is not None]
    minutes = [run.minutes for run in similar]
    result: dict[str, Any] = {
        **filters,
        "samples": len(similar),
        "confidence": _confidence(len(similar)),
        "minutes_p50": median(minutes),
        "minutes_p75": upper_quartile(minutes),
        "tokens_p50": median(run.tokens.total for run in similar),
        "quota_pct_p50": median(shares),
        "quota_pct_p75": upper_quartile(shares),
        "fits_headroom": None,
        "reason": _reason(similar, shares, headroom_pct),
    }
    p75 = result["quota_pct_p75"]
    if p75 is not None and headroom_pct is not None:
        result["fits_headroom"] = p75 <= headroom_pct
    return result


def _confidence(samples: int) -> str:
    if samples >= HIGH_CONFIDENCE_RUNS:
        return "high"
    return "medium" if samples >= MEDIUM_CONFIDENCE_RUNS else "low"


def _reason(similar: list[Run], shares: list[float], headroom_pct: float | None) -> str:
    if not similar:
        return "no similar runs"
    if not shares:
        return "no quota measured in the similar runs"
    if headroom_pct is None:
        return "no reading of the headroom"
    p75 = upper_quartile(shares) or 0.0
    verdict = "fits in" if p75 <= headroom_pct else "exceeds"
    return f"p75 of {p75:.2f}% {verdict} the headroom of {headroom_pct:.2f}%"


def _group(runs: list[Run], key: Callable[[Run], str]) -> dict[str, Any]:
    groups: dict[str, list[Run]] = defaultdict(list)
    for run in runs:
        groups[key(run)].append(run)
    summaries = {name: _describe(items) for name, items in groups.items()}
    return dict(sorted(summaries.items(), key=lambda pair: (-pair[1]["fresh_tokens"], pair[0])))


def _describe(runs: list[Run]) -> dict[str, Any]:
    tokens = sum((run.tokens for run in runs), Tokens())
    return {
        "runs": len(runs),
        "minutes": round(sum(run.minutes for run in runs), 1),
        "median_minutes": median(run.minutes for run in runs),
        "median_tokens": median(run.tokens.total for run in runs),
        "fresh_tokens": tokens.fresh,
        "tokens": {name: getattr(tokens, name) for name in ("input", "output", "cache_write", "cache_read")},
        "cost_usd": round(sum(run.cost_usd for run in runs), 2),
        "cost_partial": any(run.cost_partial for run in runs),
    }

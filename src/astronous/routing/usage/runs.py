"""Turns individual calls into runs: one per task, session, model and effort.

Pure: no file is read here. Merging with earlier runs keeps repeated collections from duplicating anything.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any

from astronous.routing.usage.model import Call, Run, Tokens
from astronous.routing.usage.pricing import PriceTable

DEFAULT_KIND = "general"
_CENT = Decimal("0.01")


def build_runs(
    calls: Iterable[Call], prices: PriceTable, kinds: Mapping[str, str], idle_gap_seconds: float
) -> list[Run]:
    """Group calls and price them. The same calls always give the same runs, in any input order.

    A silence longer than `idle_gap_seconds` between two calls is not counted as working time.
    """
    groups: dict[tuple[str, str, str, str, str, str | None], list[Call]] = defaultdict(list)
    for call in sorted(calls, key=_call_order):
        groups[(call.provider, call.account, call.task, call.origin, call.model, call.effort)].append(call)
    return [_summarize(group, prices, kinds, idle_gap_seconds) for group in groups.values()]


def _call_order(call: Call) -> tuple[Any, ...]:
    """Time first; ties are broken by every identifying field, so the input order never shows in the result."""
    identity = (call.provider, call.account, call.task, call.origin, call.model, call.effort or "")
    return (call.at, *identity, call.tokens.total)


def merge_runs(stored: Iterable[Run], collected: Iterable[Run]) -> list[Run]:
    """Keep one run per key. A shorter log window must never shrink what was already measured."""
    merged = {run.key: run for run in stored}
    for run in collected:
        known = merged.get(run.key)
        if known is None or run.tokens.total >= known.tokens.total:
            share = (
                run.quota_delta_pct
                if run.quota_delta_pct is not None or known is None
                else known.quota_delta_pct
            )
            merged[run.key] = replace(run, quota_delta_pct=share)
    return sorted(merged.values(), key=lambda run: (run.start, *run.key[:-1], run.effort or ""))


def _summarize(
    calls: Sequence[Call], prices: PriceTable, kinds: Mapping[str, str], idle_gap_seconds: float
) -> Run:
    first = calls[0]
    tokens, usd, unpriced, long_calls = Tokens(), Decimal(0), 0, 0
    for call in calls:
        cost = prices.cost(call.model, call.tokens)
        tokens += call.tokens
        usd += cost.usd
        unpriced += cost.unpriced_tokens
        long_calls += cost.long_context
    gaps = [after.at - before.at for before, after in pairwise(calls)]
    return Run(
        task=first.task,
        provider=first.provider,
        account=first.account,
        model=first.model,
        effort=first.effort,
        kind=kinds.get(first.task, DEFAULT_KIND),
        origin=first.origin,
        start=first.at,
        end=calls[-1].at,
        minutes=round(sum(gap for gap in gaps if gap <= idle_gap_seconds) / 60, 1),
        tokens=tokens,
        cost_usd=float(usd.quantize(_CENT, ROUND_HALF_UP)),
        cost_partial=unpriced > 0,
        unpriced_tokens=unpriced,
        long_context_calls=long_calls,
    )

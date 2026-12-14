"""Adds up the tokens that agent jobs reported, by who spent them and how much reached no delivery.

Takes the jobs as values: it reads no database or file, knows no price and estimates no missing reading.
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MOST_REQUESTS = 100
"""Requests listed one by one, the most expensive first; the count and the mean cover all of them."""

# LIMIT: only these names are read, so another form counts as no reading; add a mapping to the adapter when one appears.
_INPUT = ("input_tokens", "prompt_tokens")
_OUTPUT = ("output_tokens", "completion_tokens")
_CACHE_WRITE = ("cache_creation_input_tokens",)
_CACHE_READ = "cache_read_input_tokens"
_CACHED_PART_OF_INPUT = "cached_input_tokens"
_TOTAL = ("total_tokens", "tokens")


@dataclass(frozen=True)
class TokenCount:
    fresh: int
    """Computed for this job: input, output and cache writes."""
    cache_read: int = 0


@dataclass(frozen=True)
class AgentJob:
    provider: str
    account: str
    model: str
    role: str
    request: str
    """Empty for the work of a batch, which belongs to no single request."""
    rounds: int
    has_failed: bool
    is_cancelled: bool
    tokens: TokenCount | None


def read_tokens(usage: object) -> TokenCount | None:
    """Read the counts of one job as its agent reported them; nothing when there is no count at all."""
    if not isinstance(usage, Mapping):
        return None
    found = {name: int(value) for name, value in usage.items() if _is_count(value)}
    cached = found.get(_CACHED_PART_OF_INPUT, 0)
    cache_read = found.get(_CACHE_READ, 0) + cached
    parts = [found[name] for name in (*_INPUT, *_OUTPUT, *_CACHE_WRITE) if name in found]
    if parts:
        return TokenCount(max(sum(parts) - cached, 0), cache_read)
    total = next((found[name] for name in _TOTAL if name in found), None)
    return None if total is None else TokenCount(total, cache_read)


def _is_count(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0  # type: ignore[arg-type, operator]


def summarize_spending(jobs: Sequence[AgentJob], providers: Iterable[str]) -> dict[str, Any]:
    """Return the totals. `providers` are listed even without a job; `tokens` is null where nothing was read."""
    return {
        **_total(jobs),
        "providers": _group(jobs, lambda job: job.provider, providers),
        "accounts": _group(jobs, lambda job: job.account),
        "models": _group(jobs, lambda job: job.model),
        "roles": _group(jobs, lambda job: job.role),
        "requests": _requests(jobs),
        "without_delivery": _without_delivery(jobs),
    }


def _total(jobs: Sequence[AgentJob]) -> dict[str, Any]:
    read = [job.tokens for job in jobs if job.tokens]
    return {
        "tokens": sum(count.fresh for count in read) if read else None,
        "cache_read": sum(count.cache_read for count in read) if read else None,
        "jobs": len(jobs),
        "jobs_without_reading": len(jobs) - len(read),
    }


def _group(
    jobs: Sequence[AgentJob], name_of: Callable[[AgentJob], str], known: Iterable[str] = ()
) -> list[dict[str, Any]]:
    members: dict[str, list[AgentJob]] = {name: [] for name in known}
    for job in jobs:
        members.setdefault(name_of(job), []).append(job)
    groups = [{"id": name, "cost": None, **_total(found)} for name, found in members.items()]
    return sorted(groups, key=_most_expensive_first)


def _most_expensive_first(group: Mapping[str, Any]) -> tuple[int, str]:
    return -(group["tokens"] or 0), group["id"]


def _requests(jobs: Sequence[AgentJob]) -> dict[str, Any]:
    rounds = {job.request: job.rounds for job in jobs if job.request}
    own = _group([job for job in jobs if job.request], lambda job: job.request)
    return {
        "count": len(rounds),
        "mean_rounds": round(sum(rounds.values()) / len(rounds), 2) if rounds else None,
        "items": [
            {"id": item["id"], "rounds": rounds[item["id"]], "tokens": item["tokens"]}
            for item in own[:MOST_REQUESTS]
        ],
    }


def _without_delivery(jobs: Sequence[AgentJob]) -> dict[str, Any]:
    """A failed job of a cancelled request counts once."""
    total = _total(jobs)["tokens"]
    lost = _total([job for job in jobs if job.has_failed or job.is_cancelled])["tokens"] or 0
    return {
        "tokens": None if total is None else lost,
        "share": round(lost / total, 4) if total else None,
        "failed_jobs": sum(job.has_failed for job in jobs),
        "cancelled_requests": len({job.request for job in jobs if job.is_cancelled}),
    }

"""How much of each account is used, as the workers read it. `routing.usage` judges it; `placement` uses the answer.

An account nobody reads is not known to be used, so it takes work until its provider refuses.
"""

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from astronous.config.model import Account, Configuration
from astronous.coordinator.rows import select_facts, store_fact
from astronous.coordinator.store import Change
from astronous.engine.facts import LIMIT, Fact
from astronous.routing.usage import AccountForecast, QuotaRules, Reading, forecast

TRUSTED_WITHOUT_RESET_S = 3600.0
"""A reading that does not say when its window renews would close an account for ever, so it expires."""


@dataclass(frozen=True)
class WindowNote:
    """One quota window of an account, as a worker read it."""

    window: str
    used_percent: float
    resets_at: float | None
    age_s: float


def note_readings(change: Change, account: str, notes: Iterable[WindowNote]) -> None:
    """Keep the newest reading of each window, and wake who waits for a place when one has more room now."""
    key = _key(account)
    stored = select_facts(change.connection, [key]).get(key)
    known: dict[str, Any] = dict(stored.value) if stored and isinstance(stored.value, Mapping) else {}
    newer = {
        note.window: {
            "used": note.used_percent,
            "resets_at": note.resets_at,
            "read_at": change.now - note.age_s,
        }
        for note in notes
        if note.window not in known or known[note.window]["read_at"] <= change.now - note.age_s
    }
    if not newer:
        return
    store_fact(change.connection, key, Fact({**known, **newer}, observed_at=change.now))
    if any(name in known and item["used"] < known[name]["used"] for name, item in newer.items()):
        change.facts.add(f"{LIMIT}/account:{account}")


def read_quota(
    connection: sqlite3.Connection, configuration: Configuration, now: float
) -> dict[str, tuple[AccountForecast, ...]]:
    """Return what is known about each account, one item per window."""
    facts = select_facts(connection, [_key(name) for name in sorted(configuration.accounts)])
    return {
        account.name: judge(account, facts[_key(account.name)].value, now)
        for account in configuration.accounts.values()
        if _key(account.name) in facts
    }


def judge(account: Account, windows: Any, now: float) -> tuple[AccountForecast, ...]:
    """Compare each window with its ceiling: the declared one, or all of it."""
    found: list[AccountForecast] = []
    for name, item in sorted(windows.items()):
        if item["resets_at"] is None and now - item["read_at"] >= TRUSTED_WITHOUT_RESET_S:
            continue
        reading = Reading(
            item["read_at"], account.provider, account.name, name, item["used"], item["resets_at"], "worker"
        )
        found += forecast([reading], (), QuotaRules(account.ceilings.get(name, 100.0)), now)
    return tuple(found)


def _key(account: str) -> str:
    return f"account/{account}/quota.windows"

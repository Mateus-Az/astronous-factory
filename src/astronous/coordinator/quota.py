"""How much of each account is used, as the workers read it. `routing.usage` judges it; `placement` uses the answer.

An account nobody reads is not known to be used, so it takes work until its provider refuses.
The series of past readings and the window lengths serve the report only: placement judges the newest reading.
"""

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from astronous.config.model import Account, Configuration
from astronous.config.units import parse_duration
from astronous.coordinator.rows import select_facts, store_fact
from astronous.coordinator.store import Change
from astronous.engine.facts import LIMIT, Fact
from astronous.routing.usage import AccountForecast, QuotaRules, Reading, forecast, same_cycle

TRUSTED_WITHOUT_RESET_S = 3600.0
"""A reading that does not say when its window renews would close an account for ever, so it expires."""
_KEPT_S = QuotaRules.retention_days * 86400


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
    for name, item in newer.items():
        _keep_in_series(change.connection, account, name, item)
    if any(name in known and item["used"] < known[name]["used"] for name, item in newer.items()):
        change.facts.add(f"{LIMIT}/account:{account}")


def read_quota(
    connection: sqlite3.Connection, configuration: Configuration, now: float
) -> dict[str, tuple[AccountForecast, ...]]:
    """Return what is known about each account, one item per window. Reads no series, so every cycle can ask."""
    return {
        account.name: judge(account, windows, now) for account, windows in _stored(connection, configuration)
    }


def read_forecast(
    connection: sqlite3.Connection, configuration: Configuration, now: float
) -> dict[str, tuple[AccountForecast, ...]]:
    """Like `read_quota`, with the pace of use and the time until the ceiling, for a report."""
    found = {}
    for account, windows in _stored(connection, configuration):
        history = History(
            _window_hours(configuration, account),
            {name: _earlier(connection, account, name, item) for name, item in windows.items()},
        )
        found[account.name] = judge(account, windows, now, history)
    return found


@dataclass(frozen=True)
class History:
    """What tells the pace of a window: its length in hours, and the readings before the newest one."""

    window_hours: Mapping[str, float] = field(default_factory=dict)
    earlier: Mapping[str, Sequence[Reading]] = field(default_factory=dict)


def judge(
    account: Account, windows: Any, now: float, history: History | None = None
) -> tuple[AccountForecast, ...]:
    """Compare each window with its ceiling: the declared one, or all of it."""
    history = history or History()
    found: list[AccountForecast] = []
    for name, item in sorted(windows.items()):
        if item["resets_at"] is None and now - item["read_at"] >= TRUSTED_WITHOUT_RESET_S:
            continue
        readings = [*history.earlier.get(name, ()), _reading(account.provider, account.name, name, item)]
        rules = QuotaRules(account.ceilings.get(name, 100.0), window_hours=history.window_hours)
        found += forecast(readings, (), rules, now)
    return tuple(found)


def _stored(connection: sqlite3.Connection, configuration: Configuration) -> list[tuple[Account, Any]]:
    """Return the accounts somebody read, each with its newest reading per window."""
    facts = select_facts(connection, [_key(name) for name in sorted(configuration.accounts)])
    return [
        (account, facts[_key(account.name)].value)
        for account in configuration.accounts.values()
        if _key(account.name) in facts
    ]


def _reading(provider: str, account: str, window: str, item: Mapping[str, Any]) -> Reading:
    return Reading(item["read_at"], provider, account, window, item["used"], item["resets_at"], "worker")


def _window_hours(configuration: Configuration, account: Account) -> dict[str, float]:
    """Return the declared length of each window that the adapter of the account reads."""
    adapter = configuration.adapters[configuration.providers[account.provider].adapter]
    windows = adapter.settings.get("quota_reading", {}).get("windows", {})
    return {name: parse_duration(rule["length"]) / 3600 for name, rule in windows.items() if "length" in rule}


def _earlier(
    connection: sqlite3.Connection, account: Account, window: str, newest: Mapping[str, Any]
) -> list[Reading]:
    """Return the stored readings before the newest one, as far back as the pace looks.

    A flat stretch has no rows, so the share already held when that span began counts as read at its start.
    """
    # LIMIT: rows do not say when readings were missing, so a gap counts as flat and can raise the pace;
    # keep when each share was last seen if that misleads.
    rows = connection.execute(
        "SELECT max(read_at, :start) AS read_at, used_percent AS used, resets_at FROM quota_readings "
        "WHERE account = :account AND window_name = :window AND read_at < :newest AND read_at >= coalesce("
        "(SELECT max(read_at) FROM quota_readings "
        "WHERE account = :account AND window_name = :window AND read_at <= :start), :start) ORDER BY 1",
        {
            "account": account.name,
            "window": window,
            "start": newest["read_at"] - QuotaRules.series_hours * 3600,
            "newest": newest["read_at"],
        },
    )
    return [_reading(account.provider, account.name, window, row) for row in rows]


def _keep_in_series(
    connection: sqlite3.Connection, account: str, window: str, item: Mapping[str, Any]
) -> None:
    """Add a row when the used share or the quota cycle changed, and forget rows too old to matter."""
    row = connection.execute(
        "SELECT read_at, used_percent AS used, resets_at FROM quota_readings "
        "WHERE account = ? AND window_name = ? ORDER BY read_at DESC LIMIT 1",
        (account, window),
    ).fetchone()
    # The provider plays no part in telling cycles apart.
    last = _reading("", account, window, row) if row else None
    newest = _reading("", account, window, item)
    goes_on = last is not None and same_cycle(last, newest)
    if last and goes_on and last.used_pct == newest.used_pct:
        return
    connection.execute(
        "INSERT OR REPLACE INTO quota_readings VALUES (?, ?, ?, ?, ?)",
        (account, window, newest.read_at, newest.used_pct, newest.resets_at),
    )
    forget_before = newest.read_at - _KEPT_S
    if last and goes_on:
        forget_before = min(forget_before, last.read_at)  # the share held until now, however old its row
    connection.execute(
        "DELETE FROM quota_readings WHERE account = ? AND window_name = ? AND read_at < ?",
        (account, window, forget_before),
    )


def _key(account: str) -> str:
    return f"account/{account}/quota.windows"

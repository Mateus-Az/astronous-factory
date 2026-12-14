"""Reads what one cycle needs to know about machines, accounts and recent work. Changes nothing."""

import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from astronous.config.model import Configuration
from astronous.coordinator.capacity import AccountStatus, Fleet, MachineStatus, PoolStatus
from astronous.coordinator.placement import Recent, Task
from astronous.coordinator.project_queue import read_pauses
from astronous.coordinator.quota import read_quota
from astronous.coordinator.rows import SubjectRow

_PLACE_FAILURES = frozenset({"crash", "launch"})
REMEMBERED_S = 5.0
FAILURES_BEFORE_LEAVING = 2
"""Failures in a row after which a task no longer insists on its account."""


def read_fleet(connection: sqlite3.Connection, configuration: Configuration, now: float) -> Fleet:
    machines = {row["id"]: _read_machine(row) for row in connection.execute("SELECT * FROM machines")}
    quota = read_quota(connection, configuration, now)
    paused = {row["id"]: row for row in connection.execute("SELECT * FROM accounts")}
    accounts = {name: AccountStatus(quota=windows) for name, windows in quota.items()} | {
        name: AccountStatus(row["paused_until"], row["reason"], quota.get(name, ()))
        for name, row in paused.items()
    }
    pool = {
        row["id"]: PoolStatus(row["away_until"], row["reason"])
        for row in connection.execute("SELECT * FROM pool_machines")
    }
    return Fleet(configuration, machines, accounts, now, read_pauses(connection), pool)


class RecentWork:
    """Remembers `read_recent` for a moment: it only ranks accounts, by minutes, and reads the work of an hour."""

    def __init__(self) -> None:
        self._read_at = -REMEMBERED_S
        self._found: Recent = {}

    def read(self, connection: sqlite3.Connection, now: float, minutes: float) -> Recent:
        if not 0 <= now - self._read_at < REMEMBERED_S:
            self._found, self._read_at = read_recent(connection, now, minutes), now
        return self._found


def read_recent(connection: sqlite3.Connection, now: float, minutes: float) -> Recent:
    """Return which project and role each account served lately, while its prompt cache may still be warm."""
    query = (
        "SELECT account, project, slot, max(created_at) AS at FROM jobs "
        "WHERE account <> '' AND created_at > ? GROUP BY account, project, slot"
    )
    found: dict[str, list[tuple[str, str, float]]] = {}
    for row in connection.execute(query, (now - minutes * 60,)):
        role = row["slot"].split(":")[1]
        found.setdefault(row["account"], []).append((row["project"], role, (now - row["at"]) / 60))
    return {account: tuple(items) for account, items in found.items()}


def describe_task(row: SubjectRow, role: str, jobs: Iterable[sqlite3.Row]) -> Task:
    """Say what an agent is wanted for, and where the last one that did the same worked."""
    earlier = [job for job in jobs if job["account"] and job["slot"].split(":")[1] == role]
    last = earlier[-FAILURES_BEFORE_LEAVING:]
    gave_up = len(last) == FAILURES_BEFORE_LEAVING and all(job["cause"] in _PLACE_FAILURES for job in last)
    place = earlier[-1] if earlier and not gave_up else None
    return Task(
        subject=row.id,
        project=row.project,
        profile=row.profile.partition("/")[2],
        role=role,
        risk=str(row.state.get("risk", "")),
        attempt=row.round,
        account=place["account"] if place else "",
        machine=place["machine"] if place else "",
    )


def _read_machine(row: sqlite3.Row) -> MachineStatus:
    measured: Mapping[str, Mapping[str, Any]] = json.loads(row["measured"])
    held = {name: int(count) for name, count in measured.get("held", {}).items()}
    holds = {name: str(reason) for name, reason in measured.get("holds", {}).items()}
    return MachineStatus(
        row["state"], row["lease_until"], row["seen_at"], measured.get("free", {}), held, holds
    )

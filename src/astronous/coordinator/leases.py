"""Who is connected. One lease per machine covers all its jobs, so a heartbeat is one small write.

A job without its machine is not ended here: the engine orders that once the lease and its grace have passed.
"""

import json
import sqlite3
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from astronous.coordinator.errors import RefusalError
from astronous.coordinator.jobs import adopt, close_job
from astronous.coordinator.rows import dump, store_fact
from astronous.coordinator.store import Change
from astronous.engine.facts import Fact

HEARTBEATS_TO_LOSE_A_JOB = 3


@dataclass(frozen=True)
class Terms:
    lease: float
    heartbeat: float
    boot: str
    """This run of the coordinator. A session of an earlier run has to join again."""


@dataclass(frozen=True)
class Joined:
    worker_session: str
    keep: tuple[str, ...]
    stop: tuple[str, ...]


def join(
    change: Change,
    terms: Terms,
    machine: str,
    request: Mapping[str, Any],
    make_token: Callable[[], str],
) -> Joined:
    """Open a session for the worker of a machine; the session before it stops being valid.

    Args:
        request: `boot_id`, `measured`, `holds` and `holding`, a list of `{key, token}` the worker still answers for.
    """
    connection = change.connection
    worker_session = f"{terms.boot}.{make_token()}"
    connection.execute("INSERT OR IGNORE INTO machines (id) VALUES (?)", (machine,))
    holding = {item["key"]: item["token"] for item in request["holding"]}
    leased = {row["key"]: row["token"] for row in _leased(connection, machine)}
    keep = {
        key
        for key, token in holding.items()
        if leased.get(key) == token or adopt(change, machine, key, token)
    }
    for key in leased.keys() - keep:
        # The worker says it has no such agent, so nothing can still be writing for this token.
        close_job(change, key, "lost", "lost", "the worker joined without it")
    held = sum_uses(connection, machine)
    connection.execute(
        "UPDATE machines SET boot_id = ?, worker_session = ?, lease_until = ?, measured = ?, seen_at = ? WHERE id = ?",
        (
            request["boot_id"],
            worker_session,
            change.now + terms.lease,
            dump({"free": request["measured"], "held": held, "holds": request["holds"]}),
            change.now,
            machine,
        ),
    )
    change.machines.add(machine)
    change.facts.add(f"offers/{machine}")
    return Joined(worker_session, tuple(sorted(keep)), tuple(sorted(holding.keys() - keep)))


def require_session(connection: sqlite3.Connection, terms: Terms, machine: str, worker_session: str) -> None:
    """Refuse a worker that must join again, or that was replaced.

    Raises:
        RefusalError: With code `join_again` or `session_replaced`.
    """
    row = connection.execute("SELECT worker_session FROM machines WHERE id = ?", (machine,)).fetchone()
    if row and row["worker_session"] == worker_session and worker_session.startswith(f"{terms.boot}."):
        return
    if row and worker_session.startswith(f"{terms.boot}."):
        raise RefusalError(409, "session_replaced", f"another worker joined as {machine}", "Stop this one")
    raise RefusalError(
        409, "join_again", "the coordinator does not know this session", "Join again with what you hold"
    )


def renew(change: Change, terms: Terms, machine: str, reading: Mapping[str, Any]) -> None:
    """Extend the lease and keep the reading: the one write of a heartbeat.

    Args:
        reading: `free`, what the machine measured, and `holds`, what its owner answered.
    """
    held = sum_uses(change.connection, machine)
    row = change.connection.execute("SELECT measured FROM machines WHERE id = ?", (machine,)).fetchone()
    if json.loads(row["measured"]).get("holds", {}) != reading["holds"]:
        # Whoever waits for a place has to look again, as after a job that ended.
        change.facts.add(f"offers/{machine}")
    change.connection.execute(
        "UPDATE machines SET lease_until = ?, measured = ?, seen_at = ? WHERE id = ?",
        (change.now + terms.lease, dump({**reading, "held": held}), change.now, machine),
    )


def note_storage(
    change: Change, machine: str, measured: Mapping[str, float], keep_free: Mapping[str, int]
) -> None:
    """Report low storage when it starts and when it ends, not at every heartbeat."""
    if "disk" not in measured or "disk" not in keep_free:
        return
    key = f"machine/{machine}/storage.low"
    row = change.connection.execute("SELECT value FROM facts WHERE key = ?", (key,)).fetchone()
    was_low = bool(row and json.loads(row["value"]))
    is_low = measured["disk"] < keep_free["disk"]
    if is_low != was_low:
        fact = Fact(is_low, observed_at=change.now, basis=f"low-{int(change.now)}", evidence=machine)
        store_fact(change.connection, key, fact)
        change.due.add(f"machine/{machine}")


def check_held(
    change: Change, terms: Terms, machine: str, tokens: Collection[str], settled: Collection[str]
) -> list[dict[str, str]]:
    """Compare what the worker holds with what it should; return what it must stop, with the reason.

    A job granted a while ago that the worker does not hold is lost: the answer to its claim never arrived.
    """
    leased = _leased(change.connection, machine)
    known = {row["token"] for row in leased}
    patience = HEARTBEATS_TO_LOSE_A_JOB * terms.heartbeat
    stop = []
    for row in leased:
        if row["token"] in tokens:
            if row["stop_reason"]:
                stop.append({"key": row["key"], "token": row["token"], "reason": row["stop_reason"]})
        elif row["key"] not in settled and change.now - row["started_at"] > patience:
            close_job(change, row["key"], "lost", "lost", "the worker never received it, or forgot it")
    for token in sorted(set(tokens) - known):
        row = change.connection.execute("SELECT key FROM jobs WHERE token = ?", (token,)).fetchone()
        stop.append({"key": row["key"] if row else "", "token": token, "reason": "this work was given up"})
    return stop


def sum_uses(connection: sqlite3.Connection, machine: str) -> dict[str, int]:
    """Add up what the running jobs of a machine reserved, by the machine's own resource names."""
    total: dict[str, int] = {}
    for row in _leased(connection, machine):
        for name, count in _read_uses(row["uses"]).items():
            prefix, _, resource = name.partition("/")
            if prefix == f"machine:{machine}":
                total[resource] = total.get(resource, 0) + count
    return total


@lru_cache(maxsize=4096)
def _read_uses(text: str) -> Mapping[str, int]:
    """Every heartbeat reads the uses of all running jobs of a machine, and only a few different ones exist."""
    found: dict[str, int] = json.loads(text)
    return found


def extend_leases(change: Change, terms: Terms) -> list[str]:
    """Give every live machine one full lease after a restart, since none of them could renew meanwhile.

    Returns:
        The machines whose agents may still be running.
    """
    query = "SELECT id FROM machines WHERE lease_until > ?"
    live = [row["id"] for row in change.connection.execute(query, (change.now - terms.lease,))]
    _set_lease(change.connection, live, change.now + terms.lease)
    return live


def _set_lease(connection: sqlite3.Connection, machines: Iterable[str], until: float) -> None:
    connection.executemany(
        "UPDATE machines SET lease_until = ? WHERE id = ?", [(until, name) for name in machines]
    )


def _leased(connection: sqlite3.Connection, machine: str) -> list[sqlite3.Row]:
    query = (
        "SELECT key, token, uses, started_at, stop_reason FROM jobs WHERE machine = ? AND status = 'leased'"
    )
    return connection.execute(query, (machine,)).fetchall()

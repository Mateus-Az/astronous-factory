"""One heartbeat of a worker: renews the lease, takes results and observations, and answers with orders.

Repeating the same heartbeat has the same effect as sending it once.
"""

import math
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from astronous.config.model import Machine
from astronous.coordinator import leases
from astronous.coordinator.errors import RefusalError, invalid
from astronous.coordinator.jobs import accept_result, pause_account
from astronous.coordinator.leases import Terms
from astronous.coordinator.nearness import tell_about_base
from astronous.coordinator.quota import WindowNote, note_readings
from astronous.coordinator.results import LOGIN, MAX_REASON, QUOTA, Result, parse_result
from astronous.coordinator.rows import BATCH, REQUEST, select_facts, store_fact
from astronous.coordinator.store import Change
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.flow import Flow

BASE_FILES = "base.files"
"""What changed in the base since the commit the coordinator knew; bound to the new one."""
_OBSERVED = {
    "project": frozenset({"base.commit", BASE_FILES}),
    "repository": frozenset({"collision.open"}),
    "machine": frozenset({"machine.leftovers"}),
    REQUEST: frozenset({"git.merged", "agent.advice", "leftovers.proven", "leftovers.unproven"}),
    BATCH: frozenset({"git.merged", "agent.advice", "leftovers.proven", "leftovers.unproven"}),
}
"""All a worker may claim to have seen. A verdict or an approval is not here, so no worker can write one."""


@dataclass(frozen=True)
class AccountNote:
    """What a worker learned about an account."""

    id: str
    is_paused: bool = False
    paused_for_s: float | None = None
    """None while paused means until a person resumes it, as after a lost login."""
    windows: tuple[WindowNote, ...] = ()


@dataclass(frozen=True)
class Heartbeat:
    worker_session: str
    measured: Mapping[str, float]
    holding: frozenset[str] = frozenset()
    results: tuple[Result, ...] = ()
    malformed: tuple[dict[str, str], ...] = ()
    """Results that could not be read: key and reason."""
    facts: tuple[tuple[str, Fact, float], ...] = ()
    """Key, fact and its age in seconds."""
    accounts: tuple["AccountNote", ...] = ()
    receipts: tuple[int, ...] = ()
    holds: Mapping[str, str] = field(default_factory=dict)
    """Resource to why the owner of the machine keeps it; empty when it is free."""


@dataclass(frozen=True)
class Answer:
    accepted: list[str]
    refused: list[dict[str, str]]
    stop: list[dict[str, str]]
    messages: list[dict[str, Any]]


def parse_heartbeat(data: Mapping[str, Any], evidence_exists: Callable[[str], bool]) -> Heartbeat:
    """Read the body of a heartbeat. A result that cannot be read is refused alone, and the rest goes on.

    Raises:
        RefusalError: The body itself has the wrong form.
    """
    results, malformed = [], []
    for item in _items(data, "results"):
        try:
            result = parse_result(item)
            missing = [file.name for file in result.evidence if not evidence_exists(file.sha256)]
            if missing:
                raise invalid(f"evidence not stored: {', '.join(missing)}")
            results.append(result)
        except RefusalError as refusal:
            key = str(item.get("key", "")) if isinstance(item, Mapping) else ""
            malformed.append({"key": key, "reason": str(refusal)})
    return Heartbeat(
        worker_session=str(data.get("worker_session") or ""),
        measured=parse_amounts(data.get("measured")),
        holding=frozenset(str(token) for token in _items(data, "holding")),
        results=tuple(results),
        malformed=tuple(malformed),
        facts=tuple(_parse_fact(item) for item in _items(data, "facts")),
        accounts=tuple(_parse_account(item) for item in _items(data, "accounts")),
        receipts=tuple(item for item in _items(data, "receipts") if isinstance(item, int)),
        holds=parse_holds(data.get("holds")),
    )


def apply_heartbeat(
    change: Change, terms: Terms, flows: Mapping[str, Flow], machine: Machine, heartbeat: Heartbeat
) -> Answer:
    """Store everything a heartbeat brings.

    Raises:
        RefusalError: The session is not valid. Nothing is stored, and the worker keeps its results.
    """
    leases.require_session(change.connection, terms, machine.name, heartbeat.worker_session)
    accepted, refused = [], list(heartbeat.malformed)
    for result in heartbeat.results:
        reason = accept_result(change, flows, machine.name, result)
        if reason:
            refused.append({"key": result.key, "reason": reason})
        else:
            accepted.append(result.key)
    settled = {result.token for result in heartbeat.results}
    refused_keys = {item["key"] for item in refused}
    stop = leases.check_held(change, terms, machine.name, heartbeat.holding - settled, refused_keys)
    for key, fact, age in heartbeat.facts:
        _store_observation(change, machine.name, key, replace(fact, observed_at=change.now - age))
    for note in heartbeat.accounts:
        if note.is_paused:
            cause = LOGIN if note.paused_for_s is None else QUOTA
            pause_account(change, note.id, cause, note.paused_for_s or 0.0)
        if note.windows:
            note_readings(change, note.id, note.windows)
    _store_receipts(change, machine.name, heartbeat.receipts)
    leases.renew(change, terms, machine.name, {"free": heartbeat.measured, "holds": heartbeat.holds})
    leases.note_storage(change, machine.name, heartbeat.measured, machine.keep_free)
    return Answer(accepted, refused, stop, _unread(change, machine.name))


def parse_amounts(value: Any) -> dict[str, float]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not all(
        isinstance(amount, int | float) and not isinstance(amount, bool) for amount in value.values()
    ):
        raise invalid("amounts of resources must be a mapping of names to numbers")
    return {str(name): float(amount) for name, amount in value.items()}


def parse_holds(value: Any) -> dict[str, str]:
    found = value or {}
    if not isinstance(found, dict) or not all(isinstance(reason, str) for reason in found.values()):
        raise invalid("`holds` must be a mapping of resource names to texts")
    return {str(name): reason[:MAX_REASON] for name, reason in found.items()}


def _store_observation(change: Change, machine: str, key: str, fact: Fact) -> None:
    if key.rpartition("/")[2].startswith("leftovers."):
        fact = replace(fact, evidence=machine)
        # An ended subject waits for nothing, so it has to be looked at because of this.
        change.due.add(key.rpartition("/")[0])
        current = select_facts(change.connection, [key]).get(key)
        # LIMIT: only one machine at a time is remembered; the others report again and follow after it is clean.
        if not fact.value and current and current.evidence != machine:
            return
    if not store_fact(change.connection, key, fact):
        return
    change.facts.add(key)
    if key.startswith("project/"):
        project = key.split("/")[1]
        if key.endswith(BASE_FILES):
            files = fact.value if isinstance(fact.value, list) else []
            tell_about_base(change, project, fact.basis, [str(name) for name in files])
            return
        # Nothing is offered to a project before its base is known.
        change.facts |= {f"repository/{project}/batch_plan.ready", f"offers/{project}"}
        query = "SELECT id FROM subjects WHERE project = ? AND kind = ? AND ended = 0"
        for row in change.connection.execute(query, (project, BATCH)):
            change.facts.add(f"{row['id']}/base.current")


def _store_receipts(change: Change, machine: str, receipts: Collection[int]) -> None:
    change.connection.executemany(
        "UPDATE messages SET read_at = ? WHERE id = ? AND read_at IS NULL "
        "AND job_key IN (SELECT key FROM jobs WHERE machine = ?)",
        [(change.now, number, machine) for number in receipts],
    )


def _unread(change: Change, machine: str) -> list[dict[str, Any]]:
    query = (
        "SELECT id, job_key, text, priority, overdue_at FROM messages WHERE read_at IS NULL AND job_key IN "
        "(SELECT key FROM jobs WHERE machine = ? AND status = 'leased') ORDER BY id LIMIT 50"
    )
    return [
        {
            "id": row["id"],
            "key": row["job_key"],
            "text": row["text"],
            "sender": "factory",
            "priority": row["priority"],
            "overdue_s": max(change.now - row["overdue_at"], 0.0) if row["overdue_at"] else 0.0,
        }
        for row in change.connection.execute(query, (machine,))
    ]


def _parse_fact(item: Any) -> tuple[str, Fact, float]:
    if not isinstance(item, Mapping) or not isinstance(item.get("key"), str):
        raise invalid("a fact needs a `key`")
    key = item["key"]
    kind, _, rest = key.partition("/")
    name = rest.rpartition("/")[2]
    if name not in _OBSERVED.get(kind, frozenset()) or not rest.rpartition("/")[0]:
        raise RefusalError(403, "not_observable", f"a worker may not report {key!r}")
    try:
        status = FactStatus(item.get("status", FactStatus.KNOWN))
    except ValueError as error:
        raise invalid(f"the status {item.get('status')!r} of {key} is not known") from error
    age = item.get("age_s") or 0.0
    fact = Fact(
        item.get("value"), status, 0.0, str(item.get("basis") or ""), "", str(item.get("reason") or "")
    )
    return key, fact, float(age) if isinstance(age, int | float) else 0.0


def _parse_account(item: Any) -> AccountNote:
    if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
        raise invalid("a note about an account needs its `id`")
    windows = item.get("windows") or {}
    if not isinstance(windows, Mapping):
        raise invalid(f"`windows` of {item['id']} must map the name of a window to its reading")
    notes = tuple(_parse_window(item["id"], str(name), found) for name, found in windows.items())
    paused_for_s = _amount_or_null(item["id"], item, "paused_for_s")
    return AccountNote(item["id"], "paused_for_s" in item, paused_for_s, notes)


def _parse_window(account: str, name: str, item: Any) -> WindowNote:
    if not isinstance(item, Mapping) or item.get("used_percent") is None:
        raise invalid(f"window {name} of {account} needs `used_percent`")
    used, resets_at, age = (
        _amount_or_null(account, item, key) for key in ("used_percent", "resets_at", "age_s")
    )
    return WindowNote(name, used or 0.0, resets_at, age or 0.0)


def _amount_or_null(account: str, item: Mapping[str, Any], name: str) -> float | None:
    value = item.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value < math.inf:
        raise invalid(f"`{name}` of {account} must be a number, 0 or more, or null")
    return float(value)


def _items(data: Mapping[str, Any], name: str) -> list[Any]:
    found = data.get(name) or []
    if not isinstance(found, list):
        raise invalid(f"`{name}` must be a list")
    return found

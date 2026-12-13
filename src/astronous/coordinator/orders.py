"""The rows of `jobs`, as they are written when the engine orders something. `jobs` ends them."""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

from astronous.common.errors import StateError
from astronous.config.model import Adapter
from astronous.coordinator.capacity import Fleet
from astronous.coordinator.rows import SubjectRow, dump, select_facts
from astronous.coordinator.store import Change
from astronous.engine.actions import Action, ActionKind

HELD = 1e17
"""`not_before` of a job that nobody may claim until the decision behind it is on the disk."""


@dataclass
class Order:
    """One action while it is carried out."""

    change: Change
    action: Action
    project: str
    rank: int
    row: SubjectRow | None = None


def choose_machine(order: Order, fleet: Fleet) -> str:
    """Pick where a job without an offer runs: where its subject is, or where the work was done last.

    A machine that takes no new work is the last choice, since the job would wait there.
    """
    kind, _, name = order.action.subject.partition("/")
    if kind == "machine":
        return name
    found = order.action.arguments.get("facts")
    facts = found.values() if isinstance(found, Mapping) else ()
    named = [str(fact["evidence"]) for fact in facts if isinstance(fact, Mapping)]
    query = (
        "SELECT machines.id FROM machines LEFT JOIN jobs ON jobs.machine = machines.id AND jobs.subject = ? "
        "WHERE machines.lease_until > ? GROUP BY machines.id ORDER BY max(jobs.created_at) DESC, machines.id"
    )
    rows = order.change.connection.execute(query, (order.action.subject, order.change.now))
    live = [row["id"] for row in rows if row["id"] in fleet.configuration.machines]
    if not live:
        raise StateError("no machine is connected")
    willing = [machine for machine in live if not fleet.machine_obstacle(machine)]
    return next((machine for machine in named if machine in live), (willing or live)[0])


def release_held(change: Change) -> None:
    """Let workers claim the jobs that waited for the disk. Call it only when their decision is durable."""
    rows = change.connection.execute(
        "SELECT key, machine FROM jobs WHERE status = 'queued' AND not_before = ?", (HELD,)
    )
    held = rows.fetchall()
    change.connection.executemany(
        "UPDATE jobs SET not_before = 0 WHERE key = ?", [(row["key"],) for row in held]
    )
    change.machines |= {row["machine"] for row in held}


def exists(connection: sqlite3.Connection, key: str) -> bool:
    return connection.execute("SELECT 1 FROM jobs WHERE key = ?", (key,)).fetchone() is not None


def insert_job(
    order: Order,
    status: str,
    *,
    spec: str = "",
    machine: str = "",
    reason: str = "",
    not_before: float = 0.0,
    ended_at: float = 0.0,
) -> None:
    action = order.action
    slot, entry, basis, number = split_key(action)
    offer = action.arguments.get("offer")
    offer = offer if isinstance(offer, Mapping) else {}
    order.change.connection.execute(
        "INSERT INTO jobs (key, subject, kind, slot, entry, basis, number, project, machine, account, offer, uses, "
        "status, rank, spec, reason, not_before, created_at, ended_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            action.key,
            action.subject,
            str(action.kind),
            slot,
            entry,
            basis,
            number,
            order.project,
            machine,
            str(offer.get("account", "")),
            str(offer.get("id", "")),
            dump(action.arguments.get("uses") or {}),
            status,
            order.rank,
            spec,
            reason,
            not_before,
            order.change.now,
            ended_at,
        ),
    )


def split_key(action: Action) -> tuple[str, int, str, int]:
    """Read slot, entry, basis and number back from a key: `<subject>/<slot>/e<entry>/<basis>/a<number>`."""
    slot, entry, basis, number = action.key.removeprefix(f"{action.subject}/").rsplit("/", 3)
    return slot, int(entry[1:]), basis, int(number[1:])


def read_base(connection: sqlite3.Connection, project: str) -> str:
    key = f"project/{project}/base.commit"
    fact = select_facts(connection, [key]).get(key)
    return str(fact.value) if fact else ""


def find_session(connection: sqlite3.Connection, action: Action, adapters: Mapping[str, Adapter]) -> str:
    """Return the conversation to go on with: only the same machine and account can open it again.

    One that would keep the weaker model or effort of the round before is left behind.
    """
    offer = action.arguments.get("offer")
    if action.kind is not ActionKind.START_AGENT or not isinstance(offer, Mapping):
        return ""
    row = connection.execute(
        "SELECT session, machine, account, json_extract(spec, '$.adapter') AS adapter, "
        "json_extract(spec, '$.model') AS model, json_extract(spec, '$.effort') AS effort "
        "FROM jobs WHERE subject = ? AND slot = ? AND session <> '' "
        "ORDER BY created_at DESC LIMIT 1",
        (action.subject, split_key(action)[0]),
    ).fetchone()
    if not row or (row["machine"], row["account"]) != (offer["machine"], offer["account"]):
        return ""
    fixed = _fixed_by_session(adapters.get(row["adapter"]))
    return "" if any(row[name] != offer[name] for name in fixed) else str(row["session"])


def _fixed_by_session(adapter: Adapter | None) -> list[str]:
    """Return what `start` chooses and `resume` cannot change, because its command does not name it."""
    start, resume = (str(adapter.settings.get(key, "")) if adapter else "" for key in ("start", "resume"))
    return [name for name in ("model", "effort") if f"{{{name}}}" in start and f"{{{name}}}" not in resume]


def describe_command(offer: object, spec: Mapping[str, object], adapter: Adapter | None) -> str:
    """Say what the policy decided and what the command receives of it.

    A conversation that goes on runs `resume`; the machine runs `start` instead when it cannot go on with it.
    """
    if not isinstance(offer, Mapping) or not offer.get("policy"):
        return ""
    settings = adapter.settings if adapter else {}
    received = {
        key: ", ".join(
            f"{name} {spec[name]}" if _receives(settings, key, name) else f"no {name}"
            for name in ("model", "effort")
        )
        for key in ("start", "resume")
    }
    told = received["start"]
    if spec["session"] and settings.get("resume"):
        told = f"{received['resume']} (resume)"
        if received["start"] != received["resume"]:
            told += f", or {received['start']} if the machine has to start a new conversation"
    return f"; policy decided {offer['policy']}; the command of {spec['provider']} receives {told}"


def _receives(settings: Mapping[str, object], command: str, name: str) -> bool:
    given = f"{settings.get(command, '')} {settings.get('environment', '')}"
    return f"{{{name}}}" in given


def describe_switch(connection: sqlite3.Connection, action: Action) -> str:
    """Say what is not as it was the last time: a stronger model or effort, or another account and why.

    After a change of account the whole context has to be paid for again.
    """
    offer = action.arguments.get("offer")
    if action.kind is not ActionKind.START_AGENT or not isinstance(offer, Mapping):
        return ""
    row = connection.execute(
        "SELECT account, cause, json_extract(spec, '$.model') AS model, json_extract(spec, '$.effort') AS effort "
        "FROM jobs WHERE subject = ? AND slot = ? AND account <> '' "
        "ORDER BY created_at DESC LIMIT 1",
        (action.subject, split_key(action)[0]),
    ).fetchone()
    if not row:
        return ""
    before, now = (f"{found['model']} at {found['effort']}" for found in (row, offer))
    setting = f"; {now} effort, after {before}" if now != before else ""
    if row["account"] == offer["account"]:
        return setting
    return f"{setting}; switched from {row['account']} to {offer['account']} ({row['cause'] or 'still open'}), without its context"

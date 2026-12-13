"""Hands jobs to machines and takes their results. A job belongs to its machine while it holds the right token.

Nothing here judges a result; `results` reads it. A late or unknown answer changes no row.
"""

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from astronous.coordinator.moves import set_commit
from astronous.coordinator.results import LOGIN, QUOTA, Ending, Result, read_ending
from astronous.coordinator.rows import SubjectRow, dump, select_subjects, store_fact
from astronous.coordinator.store import Change
from astronous.engine.facts import Binding, Fact
from astronous.engine.flow import Flow

PER_CLAIM = 8
UNTIL_A_PERSON = 1e17
"""`paused_until` of an account that only a person may open again."""


@dataclass(frozen=True)
class Grant:
    key: str
    token: str
    spec: dict[str, Any]


def claim(
    change: Change, machine: str, free: Mapping[str, float], make_token: Callable[[], str]
) -> list[Grant]:
    """Lease the first queued jobs of a machine that fit in what it has free."""
    remaining = dict(free)
    grants: list[Grant] = []
    rows = change.connection.execute(
        "SELECT key, spec FROM jobs WHERE machine = ? AND status = 'queued' AND not_before <= ? ORDER BY rank",
        (machine, change.now),
    )
    for row in rows.fetchall():
        spec = json.loads(row["spec"])
        # A resource the worker does not measure is limited by the declared capacity alone.
        if any(remaining.get(name, count) < count for name, count in spec["uses"].items()):
            continue
        for name, count in spec["uses"].items():
            if name in remaining:
                remaining[name] -= count
        grants.append(Grant(row["key"], make_token(), spec))
        if len(grants) == PER_CLAIM:
            break
    change.connection.executemany(
        "UPDATE jobs SET status = 'leased', token = ?, started_at = ? WHERE key = ?",
        [(grant.token, change.now, grant.key) for grant in grants],
    )
    return grants


def adopt(change: Change, machine: str, key: str, token: str) -> bool:
    """Accept work that runs although its grant was lost, as after a power cut.

    Only a job still queued for the same machine qualifies, so nobody else can have it.
    """
    query = "UPDATE jobs SET status = 'leased', token = ?, started_at = ? WHERE key = ? AND machine = ? AND status = 'queued'"
    return change.connection.execute(query, (token, change.now, key, machine)).rowcount == 1


def accept_result(change: Change, flows: Mapping[str, Flow], machine: str, result: Result) -> str:
    """Close a job with its result; return an empty text, or why the result is refused.

    The same result again is accepted and changes nothing, because the worker may not have heard the answer.
    """
    job = change.connection.execute("SELECT * FROM jobs WHERE key = ?", (result.key,)).fetchone()
    if not job or job["machine"] != machine or job["token"] != result.token:
        return "unknown token"
    if job["status"] != "leased":
        return "" if job["status"] in ("finished", "failed") else f"the job is {job['status']}"
    ending = read_ending(json.loads(job["spec"]), result)
    if job["stop_reason"] and ending.status == "failed":
        ending = Ending(ending.status, ending.cause, job["stop_reason"])
    _store_evidence(change.connection, result)
    if ending.facts or ending.commit:
        _apply_ending(change, flows[job["project"]], job, ending)
    if ending.cause in (QUOTA, LOGIN):
        pause_account(change, job["account"], ending.cause, result.not_before_s)
    not_before = change.now + result.not_before_s if ending.cause == QUOTA else 0.0
    change.connection.execute(
        "UPDATE jobs SET result = ?, session = ?, not_before = ? WHERE key = ?",
        (dump(result.raw), result.session, not_before, job["key"]),
    )
    close_job(change, job["key"], ending.status, ending.cause, ending.reason)
    return ""


def close_job(change: Change, key: str, status: str, cause: str, reason: str) -> None:
    """End a job and give back what it used. The token stays, so that the same answer is recognized later."""
    row = change.connection.execute("SELECT subject, status FROM jobs WHERE key = ?", (key,)).fetchone()
    if row["status"] not in ("queued", "leased"):
        return
    change.connection.execute(
        "UPDATE jobs SET status = ?, cause = ?, reason = ?, ended_at = ? WHERE key = ?",
        (status, cause, reason, change.now, key),
    )
    change.released.append(key)
    change.due.add(row["subject"])


def pause_account(change: Change, account: str, reason: str, seconds: float) -> None:
    """Stop using an account, until its quota returns or until a person resumes it."""
    until = change.now + seconds if reason == QUOTA else UNTIL_A_PERSON
    change.connection.execute(
        "INSERT INTO accounts (id, paused_until, reason, observed_at) VALUES (?, ?, ?, ?) ON CONFLICT (id) DO UPDATE "
        "SET paused_until = max(paused_until, excluded.paused_until), reason = excluded.reason",
        (account, until, reason, change.now),
    )
    change.facts.add(f"limit/account:{account}")
    change.due.add(f"account/{account}")


def note_usage(change: Change, account: str, used_percent: float) -> None:
    change.connection.execute(
        "INSERT INTO accounts (id, used_percent, observed_at) VALUES (?, ?, ?) ON CONFLICT (id) DO UPDATE "
        "SET used_percent = excluded.used_percent, observed_at = excluded.observed_at",
        (account, used_percent, change.now),
    )


def _apply_ending(change: Change, flow: Flow, job: sqlite3.Row, ending: Ending) -> None:
    row = select_subjects(change.connection, [job["subject"]]).get(job["subject"])
    spec = json.loads(job["spec"])
    is_assembly = spec["kind"] == "assemble"
    if row and (ending.commit or is_assembly):
        # A batch that could not be assembled also failed on this base, and may be tried again on another.
        extra = {"base": spec["workspace"]["expected_base"]} if is_assembly else {}
        set_commit(change, row, ending.commit or row.commit, extra)
    for name, (value, reason) in ending.facts.items():
        basis = _basis(flow, name, job, row)
        key = f"{job['subject']}/{name}"
        fact = Fact(value, observed_at=change.now, basis=basis, evidence=job["key"], reason=reason)
        if store_fact(change.connection, key, fact):
            change.facts.add(key)


def _basis(flow: Flow, name: str, job: sqlite3.Row, row: SubjectRow | None) -> str:
    """Return what a fact is about, as it was when the job was ordered and not as it is now."""
    definition = flow.facts.get(name)
    bound = definition.bound if definition else Binding.COMMIT
    if bound is Binding.ENTRY:
        return f"e{job['entry']}"
    if bound is Binding.ROUND and row:
        return f"r{row.round}"
    if bound is Binding.COMMIT:
        return str(json.loads(job["spec"])["workspace"]["start_commit"])
    return ""


def _store_evidence(connection: sqlite3.Connection, result: Result) -> None:
    connection.executemany(
        "INSERT OR REPLACE INTO evidence VALUES (?, ?, ?, ?, ?, ?)",
        [
            (result.key, item.name, item.variant, item.sha256, item.size, item.media_type)
            for item in result.evidence
        ],
    )

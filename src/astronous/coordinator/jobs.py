"""Hands jobs to machines and takes their results. A job belongs to its machine while it holds the right token.

Nothing here judges a result; `results` reads it. A late or unknown answer changes no row.
"""

import json
import math
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from astronous.coordinator.moves import set_commit
from astronous.coordinator.nearness import tell_about_delivery
from astronous.coordinator.results import (
    EXIT,
    INVALID,
    LOGIN,
    QUOTA,
    Ending,
    Result,
    read_ending,
)
from astronous.coordinator.rows import SubjectRow, dump, is_open, select_subjects, store_fact
from astronous.coordinator.store import Change
from astronous.engine.actions import ActionKind
from astronous.engine.facts import Binding, Fact
from astronous.engine.flow import Flow
from astronous.engine.subjects import BUILDER_SLOT

PER_CLAIM = 8
UNTIL_A_PERSON = 1e17
"""`paused_until` of an account that only a person may open again."""
FAILING = "failing at once: "
"""Start of the reason of an account paused because its runs fail at once."""
_MAX_AWAY_REASON = 200
_OF_THE_ACCOUNT = frozenset({EXIT, INVALID, "crash", "launch"})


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
    # A launch carries a wait only when the machine, or the one of its pool, had no room: not now, and so not a try.
    is_turned_away = ending.cause == QUOTA or (ending.cause == "launch" and result.not_before_s > 0)
    not_before = change.now + result.not_before_s if is_turned_away else 0.0
    if is_turned_away and result.output.get("pool_machine_away"):
        _leave_pool_machine(
            change, json.loads(job["spec"]).get("pool_machine", ""), not_before, ending.reason
        )
    change.connection.execute(
        "UPDATE jobs SET result = ?, session = ?, not_before = ? WHERE key = ?",
        (dump(result.raw), result.session, not_before, job["key"]),
    )
    close_job(change, job["key"], ending.status, ending.cause, ending.reason)
    _stop_failing_account(change, flows[job["project"]], job, ending)
    return ""


def close_job(change: Change, key: str, status: str, cause: str, reason: str) -> None:
    """End a job and give back what it used. The token stays, so that the same answer is recognized later."""
    query = "SELECT subject, slot, status FROM jobs WHERE key = ?"
    row = change.connection.execute(query, (key,)).fetchone()
    if row["status"] not in ("queued", "leased"):
        return
    change.connection.execute(
        "UPDATE jobs SET status = ?, cause = ?, reason = ?, ended_at = ? WHERE key = ?",
        (status, cause, reason, change.now, key),
    )
    change.released.append(key)
    if row["slot"] == BUILDER_SLOT and not is_open(change.connection, row["subject"]):
        change.released.append(row["subject"])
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


def _leave_pool_machine(change: Change, name: str, until: float, reason: str) -> None:
    """Send nobody to a machine of a pool for a while, so that each request does not find out again by itself."""
    change.connection.execute(
        "INSERT OR REPLACE INTO pool_machines VALUES (?, ?, ?)", (name, until, reason[:_MAX_AWAY_REASON])
    )


def _stop_failing_account(change: Change, flow: Flow, job: sqlite3.Row, ending: Ending) -> None:
    """Pause an account whose runs keep failing at once, and give their tries back to the requests."""
    limit, window, account = flow.limits.fast_failures, flow.limits.fast_failure, job["account"]
    if not limit or not account or job["kind"] != ActionKind.START_AGENT or job["stop_reason"]:
        return
    if ending.cause not in _OF_THE_ACCOUNT or change.now - job["started_at"] >= window:
        return
    known = change.connection.execute(
        "SELECT reason FROM accounts WHERE id = ? AND paused_until > ?", (account, change.now)
    ).fetchone()
    # A run that was already under way when the account was paused is no fault of its request either.
    if known and known["reason"].startswith(f"{FAILING}{ending.cause} "):
        _give_back(change, [job["key"]])
        return
    last = change.connection.execute(
        "SELECT key, cause, started_at, ended_at, not_before FROM jobs "
        "WHERE account = ? AND kind = ? AND status IN ('finished', 'failed') "
        "ORDER BY ended_at DESC LIMIT ?",
        (account, ActionKind.START_AGENT, limit),
    ).fetchall()
    # A try that was given back is not counted again, so a resumed account starts from zero.
    if len(last) < limit or any(
        run["cause"] != ending.cause or run["ended_at"] - run["started_at"] >= window or run["not_before"]
        for run in last
    ):
        return
    reason = f"{FAILING}{ending.cause} {limit} times in a row, each in under {window:g} s"
    pause_account(change, account, reason, 0.0)
    _give_back(change, [run["key"] for run in last])
    _ask_about_account(change, account, f"{account} is paused, {reason}. Last: {ending.reason[:500]}")


def _give_back(change: Change, keys: list[str]) -> None:
    """Stop counting these runs as tries: the engine skips one that was turned away until after it ended."""
    for key in keys:
        query = "SELECT subject, ended_at FROM jobs WHERE key = ?"
        run = change.connection.execute(query, (key,)).fetchone()
        change.connection.execute(
            "UPDATE jobs SET not_before = ? WHERE key = ?", (math.nextafter(run["ended_at"], math.inf), key)
        )
        change.due.add(run["subject"])


def _ask_about_account(change: Change, account: str, text: str) -> None:
    subject = f"account/{account}"
    change.connection.execute(
        "INSERT INTO questions (id, purpose, subject, fact, entry, basis, text, options, evidence, asked_at) "
        "SELECT ?, 'enable_account', ?, '', 0, '', ?, '[]', '[]', ? WHERE NOT EXISTS "
        "(SELECT 1 FROM questions WHERE subject = ? AND answer IS NULL)",
        (
            f"{subject}/failing/{change.now}",
            subject,
            f"{text}\nFix it, then resume the account.",
            change.now,
            subject,
        ),
    )


def _apply_ending(change: Change, flow: Flow, job: sqlite3.Row, ending: Ending) -> None:
    row = select_subjects(change.connection, [job["subject"]]).get(job["subject"])
    spec = json.loads(job["spec"])
    is_assembly = spec["kind"] == "assemble"
    if row and (ending.commit or is_assembly):
        # A batch that could not be assembled also failed on this base, and may be tried again on another.
        extra = {"base": spec["workspace"]["expected_base"]} if is_assembly else {"files": ending.files}
        set_commit(change, row, ending.commit or row.commit, extra)
        if ending.files:
            tell_about_delivery(change, row.id, ending.files)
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

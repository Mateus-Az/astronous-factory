"""What people read: requests, questions, events and totals. Changes nothing."""

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from astronous.coordinator.capacity import FACTORY, Fleet, Limit, MachineStatus
from astronous.coordinator.errors import not_found
from astronous.coordinator.jobs import UNTIL_A_PERSON
from astronous.coordinator.rows import REQUEST, SubjectRow

PAGE = 100


def list_requests(connection: sqlite3.Connection, project: str, stage: str, after: str) -> dict[str, Any]:
    conditions, values = ["kind = ?", "id > ?"], [REQUEST, f"{REQUEST}/{after}" if after else ""]
    for column, value in (("project", project), ("stage", stage)):
        if value:
            conditions.append(f"{column} = ?")
            values.append(value)
    query = f"SELECT * FROM subjects WHERE {' AND '.join(conditions)} ORDER BY id LIMIT {PAGE}"
    items = [_summarize(SubjectRow.read(row)) for row in connection.execute(query, values)]
    return {"items": items, "next": items[-1]["id"] if len(items) == PAGE else None}


def show_request(connection: sqlite3.Connection, name: str) -> dict[str, Any]:
    row = _find(connection, name)
    jobs = connection.execute(
        "SELECT key, kind, slot, machine, account, status, cause, reason, created_at, started_at, ended_at "
        "FROM jobs WHERE subject = ? ORDER BY created_at, key",
        (row.id,),
    ).fetchall()
    evidence = connection.execute(
        "SELECT evidence.* FROM evidence JOIN jobs ON jobs.key = job_key WHERE jobs.subject IN (?, ?) "
        "ORDER BY job_key, evidence.name, variant",
        (row.id, row.batch),
    ).fetchall()
    return {
        **_summarize(row),
        "version": row.version,
        "commit": row.commit,
        "batch": row.batch,
        "round": row.round,
        "plan": dict(row.plan),
        "history": list(row.state["history"]),
        "jobs": [dict(job) for job in jobs],
        "evidence": [dict(item) for item in evidence],
    }


def explain(connection: sqlite3.Connection, name: str) -> dict[str, Any]:
    """Return every recorded decision about a request, oldest first."""
    query = (
        "SELECT journal.at, decisions.* FROM decisions JOIN journal ON journal.id = journal_id "
        "WHERE subject = ? ORDER BY journal_id, action_key"
    )
    return {"items": [_event(row) for row in connection.execute(query, (_find(connection, name).id,))]}


def list_events(connection: sqlite3.Connection, after: int) -> dict[str, Any]:
    """Return the decisions after a cycle. Cycles are never cut, so none is seen twice or skipped."""
    last = connection.execute(
        "SELECT max(journal_id) FROM (SELECT journal_id FROM decisions WHERE journal_id > ? "
        f"ORDER BY journal_id LIMIT {PAGE})",
        (after,),
    ).fetchone()[0]
    query = (
        "SELECT journal.at, decisions.* FROM decisions JOIN journal ON journal.id = journal_id "
        "WHERE journal_id > ? AND journal_id <= ? ORDER BY journal_id, subject, action_key"
    )
    rows = connection.execute(query, (after, last or after))
    return {"items": [_event(row) for row in rows], "next": last or after}


def list_questions(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = connection.execute("SELECT * FROM questions WHERE answer IS NULL ORDER BY asked_at, id")
    items = [
        {
            **{name: row[name] for name in ("id", "purpose", "subject", "basis", "text", "asked_at")},
            "options": json.loads(row["options"]),
            "evidence": json.loads(row["evidence"]),
        }
        for row in rows
    ]
    return {"items": items, "next": None}


def show_status(
    connection: sqlite3.Connection, fleet: Fleet, limits: Mapping[str, Limit], used: Mapping[str, int]
) -> dict[str, Any]:
    stages = connection.execute(
        "SELECT stage, count(*) AS total FROM subjects WHERE kind = ? GROUP BY stage", (REQUEST,)
    )
    waiting = connection.execute("SELECT count(*) FROM questions WHERE answer IS NULL").fetchone()[0]
    pools = [
        {"name": name, "used": used.get(name, 0), "limit": limit.value, "reason": limit.reason}
        for name, limit in sorted(limits.items())
    ]
    return {
        "now": fleet.now,
        "requests": {row["stage"]: row["total"] for row in stages},
        "agents": {"used": used.get(FACTORY, 0), "limit": limits[FACTORY].value},
        "pools": pools,
        "machines": [_describe_machine(fleet, name) for name in sorted(fleet.configuration.machines)],
        "accounts": [_describe_account(fleet, name) for name in sorted(fleet.configuration.accounts)],
        "oldest_wait": _oldest_wait(connection),
        "questions": waiting,
    }


def _describe_machine(fleet: Fleet, name: str) -> dict[str, Any]:
    status = fleet.machines.get(name, MachineStatus())
    is_lost = status.lease_until <= fleet.now
    return {
        "id": name,
        "state": "lost" if is_lost else status.state,
        "seen_at": status.seen_at,
        "reason": fleet.machine_obstacle(name),
        "free": dict(status.free),
    }


def _describe_account(fleet: Fleet, name: str) -> dict[str, Any]:
    status = fleet.accounts.get(name)
    is_paused = bool(status and status.paused_until > fleet.now)
    is_enabled = fleet.configuration.accounts[name].enabled
    until = status.paused_until if status and is_paused and status.paused_until < UNTIL_A_PERSON else None
    return {
        "id": name,
        "state": "paused" if is_paused else "enabled" if is_enabled else "disabled",
        "reason": status.reason if status and is_paused else "",
        "paused_until": until,
        "used_percent": status.used_percent if status else None,
    }


def _oldest_wait(connection: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the open request that is longest in its stage, with the last recorded reason."""
    row = connection.execute(
        "SELECT id, stage, since FROM subjects WHERE kind = ? AND ended = 0 ORDER BY since, id LIMIT 1",
        (REQUEST,),
    ).fetchone()
    if not row:
        return None
    reason = connection.execute(
        "SELECT reason FROM decisions WHERE subject = ? ORDER BY journal_id DESC LIMIT 1", (row["id"],)
    ).fetchone()
    return {**dict(row), "id": _short(row["id"]), "reason": reason["reason"] if reason else ""}


def _summarize(row: SubjectRow) -> dict[str, Any]:
    return {
        "id": _short(row.id),
        "project": row.project,
        "title": row.state["title"],
        "stage": row.stage,
        "priority": row.priority,
        "since": row.since,
        "reason": row.state["reason"],
    }


def _find(connection: sqlite3.Connection, name: str) -> SubjectRow:
    row = connection.execute("SELECT * FROM subjects WHERE id = ?", (f"{REQUEST}/{name}",)).fetchone()
    if not row:
        raise not_found(f"request {name}")
    return SubjectRow.read(row)


def _event(row: sqlite3.Row) -> dict[str, Any]:
    action = row["action_key"].removeprefix(f"{row['subject']}/").split("/")[0]
    return {
        "id": row["journal_id"],
        "at": row["at"],
        "subject": row["subject"],
        "action": action,
        "rule": row["rule"],
        "reason": row["reason"],
        "facts": json.loads(row["facts"]),
        "outcome": row["outcome"],
    }


def _short(subject: str) -> str:
    return subject.partition("/")[2]

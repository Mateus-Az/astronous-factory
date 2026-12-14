"""What people read: requests, questions, events and totals. Changes nothing."""

import json
import sqlite3
from collections.abc import Mapping
from typing import Any

from astronous.coordinator.capacity import FACTORY, POOL, AccountStatus, Fleet, Limit, MachineStatus
from astronous.coordinator.errors import not_found
from astronous.coordinator.held_groups import held_reasons
from astronous.coordinator.jobs import UNTIL_A_PERSON
from astronous.coordinator.quota import read_forecast
from astronous.coordinator.rows import BATCH, REQUEST, SubjectRow
from astronous.engine.situation import AREA, OPEN_REQUESTS, UNDECLARED
from astronous.routing.usage import AccountForecast

PAGE = 100
OPEN_QUESTIONS = (
    "FROM questions LEFT JOIN subjects ON subjects.id = questions.subject WHERE answer IS NULL "
    "AND (subjects.id IS NULL OR subjects.entry = questions.entry)"
)
"""Once its subject moves on, a question can no longer be answered, so nobody is asked it."""


def list_requests(connection: sqlite3.Connection, project: str, stage: str, after: str) -> dict[str, Any]:
    conditions, values = ["kind = ?", "id > ?"], [REQUEST, f"{REQUEST}/{after}" if after else ""]
    for column, value in (("project", project), ("stage", stage)):
        if value:
            conditions.append(f"{column} = ?")
            values.append(value)
    query = f"SELECT * FROM subjects WHERE {' AND '.join(conditions)} ORDER BY id LIMIT {PAGE}"
    rows = [SubjectRow.read(row) for row in connection.execute(query, values)]
    held = _reasons(connection, rows)
    items = [summarize(row, held) for row in rows]
    return {"items": items, "next": items[-1]["id"] if len(items) == PAGE else None}


def _reasons(connection: sqlite3.Connection, rows: list[SubjectRow]) -> dict[str, str]:
    """Return what keeps requests waiting that their stored reason does not say."""
    return {
        **_open_request_waits(connection, rows),
        **_area_waits(connection, rows),
        **held_reasons(connection, rows),
    }


def _open_request_waits(connection: sqlite3.Connection, rows: list[SubjectRow]) -> dict[str, str]:
    """Return the last answer to the requests that their project may not open yet."""
    reasons = {row.id: (row.project, _last_reason(connection, row.id)) for row in rows if not row.commit}
    return {
        name: reason for name, (project, reason) in reasons.items() if f"{OPEN_REQUESTS}{project} " in reason
    }


def _area_waits(connection: sqlite3.Connection, rows: list[SubjectRow]) -> dict[str, str]:
    """Name who is ahead of the requests without areas that were last refused their shared area."""
    areas = {row.id: f"{AREA}{row.project}/{UNDECLARED}" for row in rows if not row.state["areas"]}
    if not areas:
        return {}
    # Two queries, so that each uses the partial index of its status.
    jobs = connection.execute(
        "SELECT subject, uses FROM jobs WHERE status = 'queued' "
        "UNION ALL SELECT subject, uses FROM jobs WHERE status = 'leased'"
    )
    holders = {area: job["subject"] for job in jobs for area in json.loads(job["uses"])}
    waits = {}
    for name, area in areas.items():
        holder = holders.get(area)
        if holder and holder != name and area in _last_reason(connection, name):
            waits[name] = (
                f"waits for another request without areas: {_short(holder)} holds the shared area `{UNDECLARED}`"
            )
    return waits


def _last_reason(connection: sqlite3.Connection, subject: str) -> str:
    found = connection.execute(
        "SELECT reason FROM decisions WHERE subject = ? ORDER BY journal_id DESC LIMIT 1", (subject,)
    ).fetchone()
    return str(found["reason"]) if found else ""


def show_request(connection: sqlite3.Connection, name: str) -> dict[str, Any]:
    row = _find(connection, name)
    jobs = connection.execute(
        "SELECT key, kind, slot, machine, account, status, cause, reason, created_at, started_at, ended_at, "
        "coalesce(json_extract(nullif(result, ''), '$.output.sandbox.level'), '') AS sandbox "
        "FROM jobs WHERE subject = ? ORDER BY created_at, key",
        (row.id,),
    ).fetchall()
    evidence = connection.execute(
        "SELECT evidence.* FROM evidence JOIN jobs ON jobs.key = job_key WHERE jobs.subject IN (?, ?) "
        "ORDER BY job_key, evidence.name, variant",
        (row.id, row.batch),
    ).fetchall()
    return {
        **summarize(row, _reasons(connection, [row])),
        "version": row.version,
        "commit": row.commit,
        "batch": row.batch,
        "round": row.round,
        "plan": dict(row.plan),
        "risk": row.state["risk"],
        "areas": list(row.state["areas"]),
        "depends_on": [key.partition("/")[2] for key in row.state["depends_on"]],
        "history": list(row.state["history"]),
        "notes": list(row.record.get("notes", ())),
        "jobs": [dict(job) for job in jobs],
        "evidence": [dict(item) for item in evidence],
    }


def explain(connection: sqlite3.Connection, name: str) -> dict[str, Any]:
    """Return every recorded decision about a request and, apart, about the batches it was in; oldest first."""
    row = _find(connection, name)
    # Read from the members, because a request forgets its batch when it leaves it.
    batches = connection.execute(
        "SELECT id FROM subjects WHERE project = ? AND kind = ? AND EXISTS (SELECT 1 FROM "
        "json_each(record, '$.members') WHERE json_extract(value, '$.id') = ?) ORDER BY since, id",
        (row.project, BATCH, row.id),
    )
    found = [_decisions(connection, batch["id"]) for batch in batches.fetchall()]
    return {
        "items": _decisions(connection, row.id),
        "batches": [item for items in found for item in items],
        "held": _reasons(connection, [row]).get(row.id, ""),
    }


def _decisions(connection: sqlite3.Connection, subject: str) -> list[dict[str, Any]]:
    query = (
        "SELECT journal.at, decisions.* FROM decisions JOIN journal ON journal.id = journal_id "
        "WHERE subject = ? ORDER BY journal_id, action_key"
    )
    return [_event(row) for row in connection.execute(query, (subject,))]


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
    rows = connection.execute(f"SELECT questions.* {OPEN_QUESTIONS} ORDER BY asked_at, questions.id")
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
    waiting = connection.execute(f"SELECT count(*) {OPEN_QUESTIONS}").fetchone()[0]
    pools = [
        {"name": name, "used": used.get(name, 0), "limit": limit.value, "reason": limit.reason}
        for name, limit in sorted(limits.items())
    ]
    forecasts = read_forecast(connection, fleet.configuration, fleet.now)
    accounts = [
        _describe_account(fleet, name, forecasts.get(name, ()))
        for name in sorted(fleet.configuration.accounts)
    ]
    return {
        "now": fleet.now,
        "requests": {row["stage"]: row["total"] for row in stages},
        "agents": {"used": used.get(FACTORY, 0), "limit": limits[FACTORY].value},
        "pools": pools,
        "machines": [_describe_machine(fleet, name) for name in sorted(fleet.configuration.machines)],
        "pool_machines": _describe_pool_machines(fleet, limits, used),
        "accounts": accounts,
        "oldest_wait": _oldest_wait(connection),
        "questions": waiting,
    }


def _describe_machine(fleet: Fleet, name: str) -> dict[str, Any]:
    status = fleet.machines.get(name, MachineStatus())
    is_lost = status.lease_until <= fleet.now
    kept = [
        f"no new work for {resource}: {reason}"
        for resource in fleet.configuration.machines[name].capacity
        if (reason := fleet.hold_reason(name, resource))
    ]
    return {
        "id": name,
        "state": "lost" if is_lost else status.state,
        "seen_at": status.seen_at,
        "reason": fleet.machine_obstacle(name) or "; ".join(kept),
        "free": dict(status.free),
    }


def _describe_pool_machines(
    fleet: Fleet, limits: Mapping[str, Limit], used: Mapping[str, int]
) -> list[dict[str, Any]]:
    found = []
    for name, machine in sorted(fleet.configuration.pool_machines.items()):
        taken, away_until = used.get(f"{POOL}{name}", 0), fleet.away_until(name)
        full = "every slot is in use" if taken >= machine.slots else ""
        found.append(
            {
                "id": name,
                "used": taken,
                "slots": machine.slots,
                "reason": limits[f"{POOL}{name}"].reason or full,
                "away_until": away_until or None,
            }
        )
    return found


def _describe_account(fleet: Fleet, name: str, forecasts: tuple[AccountForecast, ...]) -> dict[str, Any]:
    status = fleet.accounts.get(name, AccountStatus())
    is_paused = status.paused_until > fleet.now
    is_enabled = fleet.configuration.accounts[name].enabled
    quota = [_describe_window(item, fleet.now) for item in forecasts]
    reason = status.reason if is_paused else fleet.account_obstacle(name) if is_enabled else ""
    return {
        "id": name,
        "state": "paused" if is_paused else "enabled" if is_enabled else "disabled",
        "reason": reason,
        "paused_until": status.paused_until if is_paused and status.paused_until < UNTIL_A_PERSON else None,
        "used_percent": max((float(item["used_percent"]) for item in quota), default=None),
        "quota": quota,
    }


def _describe_window(item: AccountForecast, now: float) -> dict[str, Any]:
    ends = item.status in ("watch", "critical")
    return {
        "window": item.window,
        "used_percent": 0.0 if item.renewed_since_read else item.used_pct,
        "ceiling_percent": item.ceiling_pct,
        "resets_at": item.resets_at,
        "read_at": item.read_at,
        "forecast": item.status,
        "pace_percent_per_day": _per_day(item.pace_pct_per_hour),
        "allowed_percent_per_day": _per_day(item.allowed_pace_pct_per_hour),
        "ends_at": now + item.hours_to_ceiling * 3600 if ends and item.hours_to_ceiling is not None else None,
    }


def _per_day(percent_per_hour: float | None) -> float | None:
    return None if percent_per_hour is None else round(percent_per_hour * 24, 1)


def _oldest_wait(connection: sqlite3.Connection) -> dict[str, Any] | None:
    """Return the open request that is longest in its stage, with the last recorded reason."""
    row = connection.execute(
        "SELECT * FROM subjects WHERE kind = ? AND ended = 0 ORDER BY since, id LIMIT 1",
        (REQUEST,),
    ).fetchone()
    if not row:
        return None
    held = _reasons(connection, [SubjectRow.read(row)]).get(row["id"], "").partition("\n")[0]
    return {
        "id": _short(row["id"]),
        "stage": row["stage"],
        "since": row["since"],
        "reason": held or _last_reason(connection, row["id"]),
    }


def summarize(row: SubjectRow, held: Mapping[str, str]) -> dict[str, Any]:
    return {
        "id": _short(row.id),
        "number": row.number,
        "project": row.project,
        "title": row.state["title"],
        "stage": row.stage,
        "priority": row.priority,
        "since": row.since,
        "reason": held.get(row.id) or row.state["reason"],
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

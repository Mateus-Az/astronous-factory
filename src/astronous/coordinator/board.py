"""What a kanban board shows: the stages of each project and one card per request, with who works on it and since when.

Reads in one answer what a board would otherwise ask per request. Changes nothing.
"""

import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from typing import Any

from astronous.config.model import Configuration
from astronous.coordinator.held_groups import held_reasons
from astronous.coordinator.project_queue import read_pauses
from astronous.coordinator.queries import OPEN_QUESTIONS, summarize
from astronous.coordinator.rows import REQUEST, SubjectRow, select_in
from astronous.engine.flow import Flow

DAY_S = 86_400.0
MOST_OPEN = 500
MOST_ENDED = 50


def show_board(
    connection: sqlite3.Connection, configuration: Configuration, flows: Mapping[str, Flow], now: float
) -> dict[str, Any]:
    """Return every project with how many requests each stage holds, and their cards.

    Stages come by name: an active flow is stored without the order of its file, so a board brings its own.

    Per project, cards stop at `MOST_OPEN` open requests and `MOST_ENDED` that ended in the last 7 days; the
    totals of the stages count everything, so a board can say how many it does not show.
    """
    projects, rows = [], []
    pauses = read_pauses(connection)
    for name, project in sorted(configuration.projects.items()):
        totals = {
            row["stage"]: row["total"]
            for row in connection.execute(
                "SELECT stage, count(*) AS total FROM subjects WHERE kind = ? AND project = ? GROUP BY stage",
                (REQUEST, name),
            )
        }
        stages = flows[name].subjects[REQUEST].stages
        projects.append(
            {
                "id": name,
                "group": project.group,
                "enabled": project.enabled,
                "paused": name in pauses,
                "agent_limit": project.agents,
                "stages": [{"id": stage, "total": totals.get(stage, 0)} for stage in sorted(stages)],
            }
        )
        rows += _select_shown(connection, name, now)
    held = held_reasons(connection, rows)
    work = _read_work(connection, rows, now)
    questions = _read_questions(connection)
    cards = [
        {
            **summarize(row, held),
            "batch": row.batch.partition("/")[2],
            "question": questions.get(row.id) or questions.get(row.batch),
            **work[row.id],
        }
        for row in rows
    ]
    return {"now": now, "projects": projects, "cards": cards}


def _select_shown(connection: sqlite3.Connection, project: str, now: float) -> list[SubjectRow]:
    found = connection.execute(
        "SELECT * FROM subjects WHERE kind = ? AND project = ? AND ended = 0 "
        "ORDER BY priority DESC, since, id LIMIT ?",
        (REQUEST, project, MOST_OPEN),
    ).fetchall()
    found += connection.execute(
        "SELECT * FROM subjects WHERE kind = ? AND project = ? AND ended = 1 AND since > ? "
        "ORDER BY since DESC, id LIMIT ?",
        (REQUEST, project, now - 7 * DAY_S, MOST_ENDED),
    ).fetchall()
    return [SubjectRow.read(row) for row in found]


def _read_work(
    connection: sqlite3.Connection, rows: list[SubjectRow], now: float
) -> dict[str, dict[str, Any]]:
    """Return, per request, what runs now for it or its batch, and what its agents did until now."""
    subjects = sorted({row.id for row in rows} | {row.batch for row in rows if row.batch})
    jobs = defaultdict(list)
    query = (
        "SELECT subject, kind, slot, machine, account, offer, status, started_at, ended_at, "
        "coalesce(json_extract(nullif(spec, ''), '$.effort'), '') AS effort "
        "FROM jobs WHERE started_at > 0 AND kind IN ('start_agent', 'run') AND subject IN ({}) "
    )
    for job in select_in(connection, query, subjects):
        jobs[job["subject"]].append(job)
    return {row.id: _describe_work(jobs[row.id], jobs[row.batch] if row.batch else [], now) for row in rows}


def _describe_work(own: list[sqlite3.Row], shared: list[sqlite3.Row], now: float) -> dict[str, Any]:
    agents = sorted((job for job in own if job["kind"] == "start_agent"), key=lambda job: job["started_at"])
    running = [job for job in [*own, *shared] if job["status"] == "leased"]
    return {
        "running": [_describe_job(job) for job in sorted(running, key=lambda job: job["started_at"])],
        "last_agent": _describe_job(agents[-1]) if agents else None,
        "agents_started": len(agents),
        "agent_seconds": sum((job["ended_at"] or now) - job["started_at"] for job in agents),
    }


def _describe_job(job: sqlite3.Row) -> dict[str, Any]:
    is_agent = job["kind"] == "start_agent"
    return {
        "kind": "agent" if is_agent else "check",
        "job": job["slot"].partition(":")[2],
        "machine": job["machine"],
        "account": job["account"],
        # An offer is machine/account/model, and the name of a model may have slashes of its own.
        "model": job["offer"].split("/", 2)[2] if is_agent and job["offer"].count("/") > 1 else "",
        "effort": job["effort"] if is_agent else "",
        "started_at": job["started_at"],
        "ended_at": job["ended_at"] or None,
    }


def _read_questions(connection: sqlite3.Connection) -> dict[str, str]:
    found = connection.execute(f"SELECT subject, text {OPEN_QUESTIONS} ORDER BY asked_at DESC")
    return {row["subject"]: row["text"] for row in found}

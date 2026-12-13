"""What the web page shows besides the present situation: quota, cost and how reviewers do. Measures nothing itself."""

import json
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from astronous.common.files import read_json
from astronous.coordinator.active import Active
from astronous.coordinator.errors import not_found
from astronous.coordinator.rows import REQUEST
from astronous.engine.actions import ActionKind
from astronous.observability.spending import AgentJob, read_tokens, summarize_spending

_HOUR_S = 3600
_DAY_S = 86400
_LATEST = 1000
"""Reviews that count, newest first, so that the cost does not grow with the age of the factory."""


def read_report(connection: sqlite3.Connection, home: Path, active: Active, name: str) -> dict[str, Any]:
    """Return one report. Without a usage summary, the cost report counts the tokens of the jobs in the database.

    Raises:
        RefusalError: There is no such report, or nothing was measured for it yet.
    """
    if name == "quality":
        return {"reviewers": _reviewers(connection)}
    readers = {"quota": ("forecast.json", _quota), "cost": ("summary.json", _cost)}
    if name in readers:
        file, describe = readers[name]
        measured = read_json(home / "usage" / file, None)
        if isinstance(measured, Mapping):
            return describe(measured)
        if name == "cost" and (spent := _spending(connection, active)):
            return spent
    raise not_found(f"a report {name}")


def _quota(forecast: Mapping[str, Any]) -> dict[str, Any]:
    made_at = forecast["generated_at"]
    return {
        "accounts": [
            {
                "account": item["account"],
                "window": item["window"],
                "status": item["status"],
                "ceiling_at": made_at + item["hours_to_ceiling"] * _HOUR_S
                if item["hours_to_ceiling"] is not None
                else None,
                "resets_at": item["resets_at"],
            }
            for item in forecast["accounts"]
        ]
    }


def _cost(summary: Mapping[str, Any]) -> dict[str, Any]:
    totals = summary["totals"] or {}
    return {
        "currency": "USD",
        "total": totals.get("cost_usd"),
        "since": summary["generated_at"] - summary["window_days"] * _DAY_S,
        "is_partial": bool(totals.get("cost_partial")),
        "accounts": _costs(summary["by_account"]),
        "models": _costs(summary["by_model"]),
    }


def _costs(groups: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"id": name, "cost": group["cost_usd"], "tokens": group["fresh_tokens"]}
        for name, group in groups.items()
    ]


def _spending(connection: sqlite3.Connection, active: Active) -> dict[str, Any] | None:
    """Return the tokens of every agent job that ran and ended, or nothing when there is none."""
    # LIMIT: reads every such job on each request; keep running totals when this takes too long to answer.
    rows = connection.execute(
        """
        SELECT jobs.account, jobs.status, jobs.result, jobs.started_at,
          json_extract(jobs.spec, '$.provider') AS provider, json_extract(jobs.spec, '$.model') AS model,
          json_extract(jobs.spec, '$.role') AS role, subjects.id AS subject, subjects.kind, subjects.project,
          subjects.stage, json_extract(subjects.record, '$.request.round') AS round
        FROM jobs JOIN subjects ON subjects.id = jobs.subject
        WHERE jobs.kind = ? AND jobs.started_at > 0 AND jobs.ended_at > 0 AND jobs.cause <> 'launch'
        """,
        (ActionKind.START_AGENT,),
    )
    since, jobs = None, []
    for row in rows:
        since = row["started_at"] if since is None else min(since, row["started_at"])
        jobs.append(_agent_job(row, active))
    if not jobs:
        return None
    return {
        "source": "database",
        "currency": "USD",
        "total": None,
        "since": since,
        "is_partial": True,
        **summarize_spending(jobs, active.configuration.providers),
    }


def _agent_job(row: sqlite3.Row, active: Active) -> AgentJob:
    is_request = row["kind"] == REQUEST
    # LIMIT: a request of a project that left the configuration never counts as cancelled.
    state = active.states.get(row["project"])
    result = json.loads(row["result"]) if row["result"] else {}
    return AgentJob(
        provider=row["provider"],
        account=row["account"],
        model=row["model"],
        role=row["role"],
        request=row["subject"] if is_request else "",
        rounds=row["round"] or 1,
        has_failed=row["status"] != "finished",
        is_cancelled=is_request and state is not None and row["stage"] == state.roles.cancelled,
        tokens=read_tokens(result.get("usage")),
    )


def _reviewers(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """Count per role and account. `confirmed` is null where no machine checks the findings of its reviewers."""
    rows = connection.execute(
        """
        SELECT role || ' of ' || account AS id, count(*) AS verdicts,
          sum(json_array_length(output, CASE WHEN is_settled THEN '$.settled.items' ELSE '$.findings' END)) AS findings,
          sum(CASE WHEN is_settled THEN (SELECT count(*) FROM json_each(output, '$.settled.items')
            WHERE json_extract(value, '$.status') = 'confirmed') END) AS confirmed
        FROM (SELECT json_extract(spec, '$.item') AS role, account, json_extract(result, '$.output') AS output,
            json_type(result, '$.output.settled') IS NOT NULL AS is_settled
          FROM jobs WHERE slot LIKE 'start_agent:reviewer%' AND status = 'finished' AND result <> ''
          ORDER BY rowid DESC LIMIT ?)
        GROUP BY 1 ORDER BY 1
        """,
        (_LATEST,),
    )
    return [dict(row) for row in rows]

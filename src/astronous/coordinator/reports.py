"""What the web page shows besides the present situation: quota, cost and how reviewers do. Measures nothing itself."""

import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from astronous.common.files import read_json
from astronous.coordinator.errors import not_found

_HOUR_S = 3600
_DAY_S = 86400
_LATEST = 1000
"""Reviews that count, newest first, so that the cost does not grow with the age of the factory."""


def read_report(connection: sqlite3.Connection, home: Path, name: str) -> dict[str, Any]:
    """Return one report.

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

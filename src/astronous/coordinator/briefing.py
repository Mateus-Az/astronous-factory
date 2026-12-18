"""Collects what an agent should know besides its request: how earlier tries ended, what was delivered, what it judged
and the files that the jobs of the present commit left.

Reads only, and only about the request that is ordered.
"""

import itertools
import json
import sqlite3
import time
from collections.abc import Mapping, Sequence
from typing import Any

from astronous.coordinator.confirmed_lessons import find_lessons
from astronous.coordinator.nearness import describe_note, places_of
from astronous.coordinator.orders import split_key
from astronous.coordinator.results import LOGIN, QUOTA
from astronous.coordinator.rows import SubjectRow
from astronous.engine.actions import Action, ActionKind

_MOST_ATTEMPTS = 3
_TEACHES_NOTHING = frozenset({QUOTA, LOGIN, "lost", "launch"})
"""Causes that say nothing about the work, so the next agent does not pay to read them."""
_DELIVERED = ("summary", "criteria_met", "test_proofs", "risks")
"""Parts of a builder's answer that a reviewer compares with the change."""
_MOST_FILES = 20
"""Files a reviewer receives; each one is downloaded by its machine before the agent starts."""


def read_briefing(
    connection: sqlite3.Connection,
    action: Action,
    subject: SubjectRow | None,
    *,
    goes_on: bool,
    restricted: bool,
) -> dict[str, Any]:
    """Return what goes into the input of an ordered agent, without what would be empty.

    Args:
        goes_on: The agent opens its last conversation again, so what it was told there is marked as `given`.
        restricted: The project limits its accounts, so it receives no lesson of an unknown project.
    """
    if action.kind is not ActionKind.START_AGENT:
        return {}
    rows = connection.execute(
        "SELECT slot, status, cause, reason, ended_at, spec, result FROM jobs "
        "WHERE subject = ? AND kind = ? ORDER BY rank DESC",
        (action.subject, str(ActionKind.START_AGENT)),
    ).fetchall()
    mine = [row for row in rows if row["slot"] == split_key(action)[0]]
    failed = _failed_since_last_answer(mine)
    found: dict[str, Any] = {"attempts": failed} if failed else {}
    if subject and (notes := subject.record.get("notes")):
        found["notes"] = [describe_note(note) for note in notes]
    if action.arguments.get("item"):
        return found | {
            "delivery": _last_delivery(rows),
            **_last_review(mine),
            **_open_contests(rows, split_key(action)[0]),
            **_evidence_of(connection, subject),
        }
    lessons = (
        find_lessons(
            connection,
            places_of(subject),
            names=_names(action, subject),
            environment=_machine(action),
            project=subject.project,
            restricted=restricted,
        )
        if subject and subject.plan
        else []
    )
    if lessons:
        known = {item["id"] for item in _last_input(mine).get("lessons") or ()} if goes_on else set()
        found["lessons"] = [{**lesson, "given": lesson["id"] in known} for lesson in lessons]
    return found


def _names(action: Action, subject: SubjectRow) -> tuple[str, ...]:
    """What a lesson about process can name: the profile of the request and the job that runs."""
    job = str(action.arguments.get("job", ""))
    role = str(action.arguments.get("item") or job)
    profile = subject.profile.partition("/")[2]
    return tuple(dict.fromkeys(item for item in (profile, job, role) if item))


def _machine(action: Action) -> str | None:
    """The machine the engine placed the job on, so a lesson about it can reach the job."""
    offer = action.arguments.get("offer")
    machine = offer.get("machine") if isinstance(offer, Mapping) else None
    return str(machine) if machine else None


def _last_input(rows: Sequence[sqlite3.Row]) -> dict[str, Any]:
    return (json.loads(rows[0]["spec"]).get("input") or {}) if rows else {}


def _last_output(rows: Sequence[sqlite3.Row]) -> dict[str, Any]:
    """Return what the builder said when it delivered last."""
    built = next((row for row in rows if row["status"] == "finished" and _is_builder(row)), None)
    return (json.loads(built["result"] or "{}").get("output") or {}) if built else {}


def _failed_since_last_answer(rows: Sequence[sqlite3.Row]) -> list[dict[str, str]]:
    """Return the newest tries that gave no answer, oldest first. Their reason keeps the next one from repeating it."""
    failed = itertools.takewhile(lambda row: row["status"] != "finished", rows)
    telling = [row for row in failed if row["reason"] and row["cause"] not in _TEACHES_NOTHING]
    return [
        {
            "time": time.strftime("%H:%M", time.gmtime(row["ended_at"])),
            "provider": json.loads(row["spec"])["provider"],
            "outcome": row["cause"],
            "reason": row["reason"],
        }
        for row in reversed(telling[:_MOST_ATTEMPTS])
    ]


def _last_delivery(rows: Sequence[sqlite3.Row]) -> str:
    output = _last_output(rows)
    return "\n".join(f"{name}: {_describe(output[name])}" for name in _DELIVERED if output.get(name))


def _last_review(rows: Sequence[sqlite3.Row]) -> dict[str, Any]:
    """Return the commit this role judged before, and what it found there instead of what sent the work back last."""
    judged = next((row for row in rows if row["status"] == "finished"), None)
    if judged is None:
        return {}
    commit = json.loads(judged["spec"])["workspace"]["start_commit"]
    verdict = (json.loads(judged["result"] or "{}").get("output") or {}).get("verdict", "")
    findings = (
        [{"fact": "your verdict", "value": verdict, "reason": judged["reason"]}] if judged["reason"] else []
    )
    return {"reviewed": commit, "findings": findings}


def _open_contests(rows: Sequence[sqlite3.Row], slot: str) -> dict[str, Any]:
    """Return what builders contested since this role last judged, newest proof of each finding."""
    finished = (row for row in rows if row["status"] == "finished")
    since = itertools.takewhile(lambda row: row["slot"] != slot, finished)
    found: dict[str, str] = {}
    for row in filter(_is_builder, since):
        output = json.loads(row["result"] or "{}").get("output") or {}
        for item in output.get("contested") or ():
            found.setdefault(item["finding"], item["proof"])
    contested = [{"finding": finding, "proof": proof} for finding, proof in found.items()]
    return {"contested": contested} if contested else {}


def _evidence_of(connection: sqlite3.Connection, subject: SubjectRow | None) -> dict[str, Any]:
    """Return the evidence that finished jobs left on the present commit, such as the pictures of `preview`."""
    if subject is None or not subject.commit:
        return {}
    rows = connection.execute(
        "SELECT evidence.name, variant, sha256 FROM evidence JOIN jobs ON jobs.key = job_key "
        "WHERE jobs.subject = ? AND jobs.status = 'finished' "
        "AND json_extract(nullif(jobs.spec, ''), '$.workspace.start_commit') = ? "
        "ORDER BY jobs.created_at DESC, evidence.name, variant LIMIT ?",
        (subject.id, subject.commit, _MOST_FILES),
    ).fetchall()
    return {"evidence": [dict(row) for row in rows]} if rows else {}


def _is_builder(row: sqlite3.Row) -> bool:
    return bool(json.loads(row["spec"]).get("access") == "write")


def _describe(value: object) -> str:
    if isinstance(value, Mapping):
        return "; ".join(f"{name}: {item}" for name, item in value.items() if item)
    if isinstance(value, list | tuple):
        return "".join(f"\n- {_describe(item)}" for item in value)
    return str(value)

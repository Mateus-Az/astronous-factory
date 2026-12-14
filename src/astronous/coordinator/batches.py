"""Groups requests that passed their checks into batches. How to group is decided by `merge_train`'s planner."""

import hashlib
import sqlite3
from collections.abc import Mapping
from typing import Any

from astronous.common.errors import StateError
from astronous.coordinator.moves import collecting_stage
from astronous.coordinator.rows import (
    BATCH,
    REQUEST,
    SubjectRow,
    dump,
    select_facts,
    select_subjects,
)
from astronous.coordinator.store import Change
from astronous.engine.actions import Action
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.flow import Flow
from astronous.quality.merge_train.model import Candidate, Track
from astronous.quality.merge_train.planner import Facts, Policy, plan_batches
from astronous.quality.merge_train.settings import Settings


def ready_batch(
    connection: sqlite3.Connection, project: str, flow: Flow, settings: Settings, now: float
) -> Fact:
    """Return the members of the next batch as a fact; an empty list when there is none, with the reason."""
    rows = connection.execute(
        "SELECT stage FROM subjects WHERE project = ? AND kind = ? AND ended = 0", (project, BATCH)
    )
    open_batches = sum(not flow.subjects[BATCH].stages[row["stage"]].landed for row in rows)
    if open_batches >= settings.max_lanes:
        return Fact([], observed_at=now, reason=f"{open_batches} batch(es) are already open")
    base_key = f"project/{project}/base.commit"
    base = select_facts(connection, [base_key]).get(base_key)
    if not base:
        return Fact(status=FactStatus.UNKNOWN, reason="no machine reported the base commit yet")
    waiting = _waiting(connection, project, flow)
    sizes = {Track.STANDARD: settings.max_standard_batch, Track.ISOLATED: settings.max_isolated_batch}
    policy = Policy(sizes, settings.standard_risks, settings.isolated_areas)
    candidates = _candidates(connection, waiting)
    plan = plan_batches(Facts(candidates, (), {}, str(base.value), (), (), {}), policy)
    for batch in plan.batches:
        members = [item.id for item in batch.candidates]
        group = _group(waiting, members)
        key = f"repository/{project}/group.{group}"
        failed = select_facts(connection, [key]).get(key)
        if not failed or failed.value != base.value:
            # With the base, because the engine orders one batch per basis and a new base deserves another try.
            again = f"-{failed.basis}" if failed and failed.basis else ""
            return Fact(members, observed_at=now, basis=f"{group}-{str(base.value)[:12]}{again}")
    return Fact([], observed_at=now, reason="no group of requests is ready")


def create_batch(change: Change, project: str, flow: Flow, action: Action) -> str:
    """Store a batch with the members that were planned.

    Raises:
        StateError: A member moved, changed or entered another batch in the meantime.
    """
    found = action.arguments.get("facts")
    planned = found.get("batch_plan.ready") if isinstance(found, Mapping) else None
    names = [str(name) for name in planned["value"]] if isinstance(planned, Mapping) else []  # type: ignore[union-attr]
    rows = select_subjects(change.connection, names)
    waiting = _waiting(change.connection, project, flow)
    if not names or not set(names) <= set(waiting):
        raise StateError("the requests of this batch changed before it was created")
    number = _next_number(change.connection)
    batch = f"{BATCH}/b-{number}"
    members = [_member(rows[name]) for name in names]
    record = {"members": members, "base": "", "group": _group(waiting, names)}
    initial = flow.subjects[BATCH].initial
    change.connection.execute(
        "INSERT INTO subjects (id, kind, project, profile, stage, since, record) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (batch, BATCH, project, f"{project}/{BATCH}", initial, change.now, dump(record)),
    )
    change.connection.executemany(
        "UPDATE subjects SET batch = ? WHERE id = ?", [(batch, name) for name in names]
    )
    change.due |= {batch, *names}
    return batch


def members_changed(batch: SubjectRow, members: Mapping[str, SubjectRow]) -> bool:
    """Tell whether a batch still contains what it was assembled from."""
    return any(
        member["id"] not in members
        or members[member["id"]].batch != batch.id
        or members[member["id"]].commit != member["commit"]
        for member in batch.members
    )


def _waiting(connection: sqlite3.Connection, project: str, flow: Flow) -> dict[str, SubjectRow]:
    rows = connection.execute(
        "SELECT * FROM subjects WHERE project = ? AND kind = ? AND stage = ? AND ended = 0 AND batch = ''",
        (project, REQUEST, collecting_stage(flow)),
    )
    return {row["id"]: SubjectRow.read(row) for row in rows}


def _candidates(connection: sqlite3.Connection, waiting: Mapping[str, SubjectRow]) -> tuple[Candidate, ...]:
    """Describe the requests to the planner; a dependency that already ended no longer holds anybody."""
    names = sorted({name for row in waiting.values() for name in row.state["depends_on"]})
    ended = {
        name
        for name, row in select_subjects(connection, names).items()
        if row.state.get("branch", {})["merged"]
    }
    return tuple(
        Candidate(
            id=row.id,
            commit=row.commit,
            risk=row.state["risk"],
            areas=tuple(row.state["areas"]),
            depends_on=tuple(name for name in row.state["depends_on"] if name not in ended),
            ready_since=row.since,
        )
        for row in waiting.values()
    )


def _member(row: SubjectRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "commit": row.commit,
        "areas": list(row.state["areas"]),
        "depends_on": list(row.state["depends_on"]),
    }


def _group(rows: Mapping[str, SubjectRow], names: list[str]) -> str:
    text = "\n".join(sorted(f"{name} {rows[name].commit}" for name in names))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _next_number(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT value FROM meta WHERE key = 'batches'").fetchone()
    number = int(row["value"]) + 1 if row else 1
    connection.execute("INSERT OR REPLACE INTO meta VALUES ('batches', ?)", (str(number),))
    return number

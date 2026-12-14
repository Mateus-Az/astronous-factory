"""Reads and writes rows as the values the engine works on. No rule lives here."""

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.engine.actions import ActionKind
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.flow import WATCHING
from astronous.engine.situation import OPEN_REQUESTS
from astronous.engine.subjects import BUILDER_SLOT, Subject, Work, WorkStatus

REQUEST = "request"
NUMBER = "number"
"""Key of a record: the short number of a request in its project. Requests from before it have none."""
BATCH = "batch"
OPEN = ("queued", "leased")
_PER_QUERY = 500
REFRESH_S = 60.0
"""A repeated observation is written at most this often."""
_WORK = frozenset(
    {ActionKind.START_AGENT, ActionKind.RUN, ActionKind.MERGE, ActionKind.CLEAN_UP, ActionKind.MOVE}
)
_NOT_THE_PLACE = frozenset({"stopped", "invalid_output", "silence", "timeout"})
"""Failures of the agent. The same place may try again, where its conversation can go on; after a machine failure
the engine prefers an offer that was not tried."""
_NOT_STARTED = "launch"
"""Cause of a job that its machine could not start."""
_KEEPS_OPEN = (
    f"slot = '{BUILDER_SLOT}' AND (status IN {OPEN} OR (started_at > 0 AND cause <> '{_NOT_STARTED}'))"
)
"""Jobs that make their request count as open: an ordered builder too, or its place would be given away."""
_STATUS = {
    "queued": WorkStatus.OPEN,
    "leased": WorkStatus.OPEN,
    "finished": WorkStatus.FINISHED,
    "failed": WorkStatus.FAILED,
    "lost": WorkStatus.LOST,
}


def dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


@dataclass(frozen=True)
class SubjectRow:
    """A request or a batch, with the parts of its record that the rest of the package reads."""

    id: str
    kind: str
    project: str
    profile: str
    stage: str
    entry: int
    version: int
    priority: int
    since: float
    moves: int
    commit: str
    batch: str
    record: dict[str, Any]

    @classmethod
    def read(cls, row: sqlite3.Row) -> "SubjectRow":
        return cls(
            row["id"],
            row["kind"],
            row["project"],
            row["profile"],
            row["stage"],
            row["entry"],
            row["version"],
            row["priority"],
            row["since"],
            row["moves"],
            row["commit_id"],
            row["batch"],
            json.loads(row["record"]),
        )

    @property
    def state(self) -> Mapping[str, Any]:
        """The record of `engine.state`; empty for a batch."""
        found: Mapping[str, Any] = self.record.get("request", {})
        return found

    @property
    def number(self) -> int | None:
        found: int | None = self.record.get(NUMBER)
        return found

    @property
    def plan(self) -> Mapping[str, Any]:
        """What was asked: `text` and `done_when`. Its risk and areas are in `state`."""
        found: Mapping[str, Any] = self.record.get("plan", {})
        return found

    @property
    def members(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.record.get("members", [])
        return found

    @property
    def round(self) -> int:
        return int(self.state.get("round", 1))

    def to_subject(self, jobs: Iterable[sqlite3.Row], position: int) -> Subject:
        """Describe it to the engine. `position` 0 is the first in the fair order."""
        jobs = list(jobs)
        return Subject(
            kind=self.kind,
            id=self.id.partition("/")[2],
            stage=self.stage,
            entry=self.entry,
            version=self.version,
            since=self.since,
            round=self.round,
            reworks=int(self.state.get("reworks", 0)),
            moves=self.moves,
            commit=self.commit,
            # The engine serves higher numbers first.
            priority=-position,
            profile=self.profile,
            repository=self.project,
            areas=tuple(self.state.get("areas", ())),
            work=read_work(jobs),
            issued=frozenset(job["key"] for job in jobs),
        )


def watched_subject(key: str, project: str, jobs: Iterable[sqlite3.Row]) -> Subject:
    """Describe a machine, an account or a repository; none of them is stored."""
    kind, _, name = key.partition("/")
    jobs = list(jobs)
    issued = frozenset(job["key"] for job in jobs)
    return Subject(kind, name, WATCHING, repository=project, work=read_work(jobs), issued=issued)


def read_work(jobs: Iterable[sqlite3.Row]) -> tuple[Work, ...]:
    return tuple(
        Work(
            key=job["key"],
            slot=job["slot"],
            entry=job["entry"],
            basis=job["basis"],
            number=job["number"],
            status=_STATUS[job["status"]],
            offer="" if job["cause"] in _NOT_THE_PLACE else job["offer"],
            # A job nobody took yet still depends on its machine: when that is lost, so is the job.
            lease_until=job["lease_until"] or 0.0 if job["status"] in OPEN else 0.0,
            ended_at=job["ended_at"],
            not_before=0.0 if job["status"] in OPEN else job["not_before"],
            session=job["session"],
            reason=job["reason"] or job["cause"],
            has_started=job["started_at"] > 0 and job["cause"] != _NOT_STARTED,
        )
        for job in jobs
        if job["kind"] in _WORK
    )


def select_subjects(connection: sqlite3.Connection, ids: Sequence[str]) -> dict[str, SubjectRow]:
    rows = select_in(connection, "SELECT * FROM subjects WHERE id IN ({})", ids)
    return {row["id"]: SubjectRow.read(row) for row in rows}


_READ_OF_A_JOB = (
    *("key", "subject", "kind", "slot", "entry", "basis", "number", "machine", "account", "offer"),
    *("status", "cause", "reason", "session", "not_before", "started_at", "ended_at"),
)
"""Without the specification and the result, which are most of a row and which no decision reads."""


def select_jobs(connection: sqlite3.Connection, subjects: Sequence[str]) -> dict[str, list[sqlite3.Row]]:
    """Return the jobs of each subject, with the lease of the machine they are on."""
    columns = ", ".join(f"jobs.{name}" for name in _READ_OF_A_JOB)
    query = (
        f"SELECT {columns}, machines.lease_until FROM jobs LEFT JOIN machines ON machines.id = jobs.machine "
        "WHERE jobs.subject IN ({}) ORDER BY jobs.created_at, jobs.key"
    )
    found: dict[str, list[sqlite3.Row]] = {subject: [] for subject in subjects}
    for row in select_in(connection, query, subjects):
        found[row["subject"]].append(row)
    return found


def is_open(connection: sqlite3.Connection, request: str) -> bool:
    query = f"SELECT 1 FROM jobs WHERE subject = ? AND {_KEEPS_OPEN}"
    return connection.execute(query, (request,)).fetchone() is not None


def select_open_requests(connection: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Return each request that started and did not end, with the place it holds."""
    query = (
        "SELECT id, project FROM subjects WHERE ended = 0 AND kind = ? AND EXISTS "
        f"(SELECT 1 FROM jobs WHERE subject = subjects.id AND {_KEEPS_OPEN})"
    )
    rows = connection.execute(query, (REQUEST,))
    return {row["id"]: {f"{OPEN_REQUESTS}{row['project']}": 1} for row in rows}


def select_facts(connection: sqlite3.Connection, keys: Sequence[str]) -> dict[str, Fact]:
    rows = select_in(connection, "SELECT * FROM facts WHERE key IN ({})", keys)
    return {row["key"]: read_fact(row) for row in rows}


def read_fact(row: sqlite3.Row) -> Fact:
    return Fact(
        json.loads(row["value"]),
        FactStatus(row["status"]),
        row["observed_at"],
        row["basis"],
        row["evidence"],
        row["reason"],
    )


def store_fact(connection: sqlite3.Connection, key: str, fact: Fact) -> bool:
    """Write a fact; True when it says something new."""
    values = (dump(fact.value), str(fact.status), fact.basis, fact.reason)
    query = "SELECT value, status, basis, reason, observed_at FROM facts WHERE key = ?"
    current = connection.execute(query, (key,)).fetchone()
    is_new = not current or tuple(current)[:4] != values
    # The time still has to move on, because some facts are only good for minutes.
    if is_new or fact.observed_at - current["observed_at"] >= REFRESH_S:
        row = (key, *values[:3], fact.observed_at, fact.evidence, fact.reason)
        connection.execute("INSERT OR REPLACE INTO facts VALUES (?, ?, ?, ?, ?, ?, ?)", row)
    return is_new


def select_in(connection: sqlite3.Connection, query: str, values: Sequence[str]) -> Iterator[sqlite3.Row]:
    """Run a query with `IN ({})` over any number of values."""
    for start in range(0, len(values), _PER_QUERY):
        part = values[start : start + _PER_QUERY]
        yield from connection.execute(query.format(", ".join("?" * len(part))), tuple(part))

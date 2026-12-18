"""Keeps `lessons` in step with the factory: proposes one for what was sent back, hands the confirmed ones to the
decisions, and records who received which and how that ended.

Runs beside the decisions and never in them. What ended in the last seconds before a crash is not learned from.
"""

import json
import queue
import sqlite3
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.files import read_yaml
from astronous.coordinator import rejections
from astronous.coordinator.confirmed_lessons import store_confirmed
from astronous.coordinator.people import bare_reason
from astronous.coordinator.repeat import repeat
from astronous.coordinator.results import EXIT
from astronous.coordinator.rows import REQUEST, select_facts
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.store import Change
from astronous.engine.actions import ActionKind
from astronous.knowledge.lessons.service import note_given, propose, record_outcome
from astronous.knowledge.lessons.settings import build_settings
from astronous.knowledge.lessons.store import Store

EVERY_S = 5.0
_NOTES = ("/answer.choice", "/approval.rejected")
"""Facts that hold what a person wrote when work was sent back."""


@dataclass(frozen=True)
class _Built:
    """The last delivery of a request."""

    key: str = ""
    files: tuple[str, ...] = ()
    lessons: tuple[str, ...] = ()
    """Ids of the lessons its agent received."""
    project: str = ""


@dataclass(frozen=True)
class _Rejection:
    built: _Built
    proposals: Sequence[dict[str, Any]]


class LessonKeeper:
    is_wanted = True
    """A person may confirm a lesson at any time; while there is none it only looks at the date of one file."""

    def __init__(self, runtime: Runtime, home: Path, clock: Clock) -> None:
        """Read the settings from `rules.lessons` and `config/lessons.yaml`.

        Raises:
            ConfigError: One of them has a mistake.
        """
        own = read_yaml(home / "config" / "lessons.yaml", {}) or {}
        self._settings = build_settings({**own, **runtime.active.configuration.rules.get("lessons", {})})
        self._runtime = runtime
        self._clock = clock
        self._store = Store(home / "lessons")
        self._file = home / "lessons" / "lessons.yaml"
        self._published: tuple[int, ...] | None = None
        self._news: queue.SimpleQueue[tuple[list[str], list[str]]] = queue.SimpleQueue()
        if self._settings.collect:
            runtime.store.listen(self._note)

    def run(self, stop: threading.Event) -> None:
        repeat(self.look, EVERY_S, stop, "the lessons could not be kept")

    def look(self) -> None:
        """Learn from what ended since the last time, then publish the lessons a person confirmed."""
        jobs, facts = self._take_news()
        if jobs or facts:
            with self._runtime.store.database.read() as connection:
                rows = [row for key in jobs if (row := _read_job(connection, key))]
                given = [(row["key"], _lessons_of(row)) for row in rows]
                rejected = [item for row in rows for item in _read_rejections(connection, row)]
                rejected += [item for key in facts for item in _read_notes(connection, key)]
                merged = [built for key in facts if (built := self._read_merged(connection, key))]
            self._record(given, rejected, merged)
        self._publish()

    def _note(self, change: Change) -> None:
        # On the thread that writes, so nothing is read here.
        facts = sorted(key for key in change.facts if key.endswith((*_NOTES, "/ended")))
        if change.released or facts:
            self._news.put((list(change.released), facts))

    def _take_news(self) -> tuple[list[str], list[str]]:
        jobs: list[str] = []
        facts: list[str] = []
        while not self._news.empty():
            ended, told = self._news.get()
            jobs += ended
            facts += told
        return jobs, facts

    def _read_merged(self, connection: sqlite3.Connection, key: str) -> _Built | None:
        subject, _, name = key.rpartition("/")
        if name != "ended" or not subject.startswith(f"{REQUEST}/"):
            return None
        row = connection.execute("SELECT project, stage FROM subjects WHERE id = ?", (subject,)).fetchone()
        states = self._runtime.active.states
        is_merged = row and row["project"] in states and row["stage"] == states[row["project"]].roles.done
        return _read_built(connection, subject) if is_merged else None

    def _record(
        self,
        given: Iterable[tuple[str, tuple[str, ...]]],
        rejected: Iterable[_Rejection],
        merged: Iterable[_Built],
    ) -> None:
        now = self._clock()
        for key, lessons in given:
            if lessons:
                note_given(self._store, lessons, key, now)
        for item in rejected:
            proposals = [{**raw, "project": item.built.project} for raw in item.proposals]
            found = propose(self._store, proposals, self._settings, now)
            if item.built.lessons:
                # LIMIT: only a failure with the same rule counts as the same one; a reviewer who says it in other
                # words does not. Then the share of successes in `lessons audit` is what shows a useless lesson.
                repeated = sorted(set(found) & set(item.built.lessons))
                record_outcome(self._store, item.built.key, False, repeated, now)
        for built in merged:
            if built.lessons:
                record_outcome(self._store, built.key, True, (), now)

    def _publish(self) -> None:
        status = self._file.stat() if self._file.exists() else None
        changed = (status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns) if status else ()
        if changed == self._published:
            return
        lessons = self._store.lessons()
        self._runtime.store.change(lambda change: store_confirmed(change, lessons, self._settings.search))
        self._published = changed


def _read_job(connection: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    """Return a job a machine did; other rows of the table only say that something was ordered once."""
    query = "SELECT key, subject, kind, cause, reason, spec, result FROM jobs WHERE key = ? AND spec <> '' AND result <> ''"
    row: sqlite3.Row | None = connection.execute(query, (key,)).fetchone()
    return row


def _read_rejections(connection: sqlite3.Connection, row: sqlite3.Row) -> list[_Rejection]:
    spec = json.loads(row["spec"])
    output = json.loads(row["result"]).get("output") or {}
    if spec["kind"] == "agent" and output.get("verdict") == "changes":
        built = _read_built(connection, row["subject"])
        return [_Rejection(built, rejections.from_findings(row["key"], output.get("findings"), built.files))]
    if spec["kind"] == "command" and row["cause"] == EXIT and row["subject"].startswith(f"{REQUEST}/"):
        culprits = [row["subject"]]
    elif spec["kind"] == "isolate":
        # The tests of a batch name nobody; who broke them is known only now.
        culprits = [str(item) for item in output.get("culprits") or ()]
    else:
        return []
    found = []
    for subject in culprits:
        built = _read_built(connection, subject)
        key = f"{row['key']}/{subject}"
        found.append(_Rejection(built, rejections.from_check(spec["job"], key, row["reason"], built.files)))
    return found


def _read_notes(connection: sqlite3.Connection, key: str) -> list[_Rejection]:
    """Return what a person wrote about each request they sent back; a bare answer teaches nothing."""
    if not key.endswith(_NOTES):
        return []
    subject = key.rpartition("/")[0]
    fact = select_facts(connection, [key])[key]
    answered = connection.execute(
        "SELECT answer, answered_by FROM questions WHERE subject = ? AND answer IS NOT NULL "
        "ORDER BY answered_at DESC LIMIT 1",
        (subject,),
    ).fetchone()
    is_bare = answered and fact.reason == bare_reason(answered["answered_by"], answered["answer"])
    if is_bare or fact.value in ("accept", "cancel"):
        return []
    requests = [str(item) for item in fact.value] if isinstance(fact.value, list) else [subject]
    built = {request: _read_built(connection, request) for request in requests}
    return [
        _Rejection(item, rejections.from_note(f"{key}/{request}/{fact.observed_at}", fact.reason, item.files))
        for request, item in built.items()
    ]


def _read_built(connection: sqlite3.Connection, subject: str) -> _Built:
    owner = connection.execute("SELECT project FROM subjects WHERE id = ?", (subject,)).fetchone()
    project = owner["project"] if owner else ""
    rows = connection.execute(
        "SELECT key, spec, result FROM jobs WHERE subject = ? AND kind = ? AND status = 'finished' "
        "ORDER BY rank DESC",
        (subject, str(ActionKind.START_AGENT)),
    )
    for row in rows:
        if json.loads(row["spec"]).get("access") == "write":
            files = (json.loads(row["result"]).get("output") or {}).get("files") or ()
            return _Built(row["key"], tuple(str(item) for item in files), _lessons_of(row), project)
    return _Built(project=project)


def _lessons_of(row: sqlite3.Row) -> tuple[str, ...]:
    given = (json.loads(row["spec"]).get("input") or {}).get("lessons") or ()
    return tuple(str(item["id"]) for item in given)

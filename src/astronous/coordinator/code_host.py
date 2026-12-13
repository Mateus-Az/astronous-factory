"""The factory's side of `delivery.host`: issues become requests, and what a person approves becomes a pull request.

What a request or a person may do is decided where it always is, in `intake` and `people`. The proof that work reached
the target branch still comes from Git and never from the host.
"""

import logging
import os
import re
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from functools import partial
from pathlib import Path

from astronous.common.clock import Clock
from astronous.common.errors import AstronousError
from astronous.coordinator import intake, people
from astronous.coordinator.errors import RefusalError
from astronous.coordinator.rows import REQUEST, SubjectRow, select_subjects
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.store import Change
from astronous.delivery.host import (
    Connector,
    Delivery,
    Event,
    EventKind,
    Evidence,
    HostUnavailableError,
    Report,
    Result,
    Settings,
    build_connector,
    load_projects,
    watch,
)

_log = logging.getLogger(__name__)
SHOWN_AFTER_END_S = 7 * 86400.0
"""How long the end of a request or a batch is still told to the host."""
DONE_WHEN = "What the issue asks for works, and a test proves it."
_DONE_WHEN = re.compile(
    r"^#+[ \t]*done when[ \t]*:?[ \t]*\n(.*?)(?=^#|\Z)", re.IGNORECASE | re.MULTILINE | re.DOTALL
)
_ANSWERS = {EventKind.APPROVED: "approve", EventKind.REJECTED: "reject"}


class CoordinatorFactory:
    """One project, as its code host sees it."""

    def __init__(self, runtime: Runtime, project: str) -> None:
        self._runtime = runtime
        self._project = project

    def accept(self, event: Event) -> bool:
        """Carry out what happened on the host. The same event again changes nothing.

        Raises:
            HostUnavailableError: The queue is full. The host is read again later, and nothing is lost.
        """
        try:
            if event.kind is EventKind.REQUESTED:
                self._request(event)
            elif event.kind is EventKind.WITHDRAWN:
                self._runtime.store.change_durably(lambda change: _withdraw(change, event))
            elif event.kind in _ANSWERS:
                flows = self._runtime.active.flows
                self._runtime.store.change_durably(
                    lambda change: people.answer(change, flows, _read_answer(change, event))
                )
            elif event.kind is not EventKind.MERGED:
                # LIMIT: an edit or a comment does not reach a request that exists; change it in the factory.
                _log.warning("%s: %s on the code host changes nothing here", event.request, event.kind)
        except RefusalError as error:
            if error.code == "queue_full":
                raise HostUnavailableError(str(error)) from error
            _log.warning("%s: %s on the code host was refused: %s", event.request, event.kind, error)
        return True

    def deliveries(self) -> Iterator[Delivery]:
        """Return the requests that came from issues, and what has a question about its commit."""
        with self._runtime.store.database.read() as connection:
            rows = connection.execute(
                "SELECT id FROM subjects WHERE project = :project AND (ended = 0 OR since > :since) AND "
                "(substr(id, 1, length(:issue)) = :issue "
                "OR (id, commit_id) IN (SELECT subject, basis FROM questions WHERE basis <> '')) ORDER BY id",
                {
                    "project": self._project,
                    "since": self._runtime.store.clock() - SHOWN_AFTER_END_S,
                    "issue": f"{REQUEST}/{self._project}-issue-",
                },
            ).fetchall()
            subjects = select_subjects(connection, [row["id"] for row in rows])
            found = [_describe(connection, subjects[name]) for name in sorted(subjects)]
        yield from found

    def _request(self, event: Event) -> None:
        active = self._runtime.active
        project = active.configuration.projects[self._project]
        wanted = _DONE_WHEN.search(event.text)
        body = {
            "project": self._project,
            "title": event.title or event.request,
            "text": event.text.strip() or event.title or event.request,
            "done_when": (wanted[1].strip() if wanted else "") or DONE_WHEN,
            "request_id": event.request,
        }
        new = intake.parse_request(body)
        limit = active.configuration.factory.queued_requests
        flow = active.flows[project.name]
        self._runtime.store.change_durably(
            lambda change: intake.create_request(change, project, flow, new, limit)
        )


class CodeHosts:
    """The projects of `host.yaml`, each with a thread of its own, so a slow host delays nobody."""

    def __init__(
        self, runtime: Runtime, home: Path, clock: Clock, environ: Mapping[str, str] = os.environ
    ) -> None:
        """Read the settings and the tokens.

        Raises:
            ConfigError: `host.yaml` has a mistake, or a token cannot be read.
        """
        self._stop = threading.Event()
        self._bells: list[threading.Event] = []
        self._threads: list[threading.Thread] = []
        for name, settings in load_projects(home / "config" / "host.yaml").items():
            if name not in runtime.active.flows:
                _log.warning("host.yaml names %s, which is not a project of this factory", name)
                continue
            # Not the folder of `astronous host`: what one of them has read, the other would never see.
            root = home / "host" / name / "coordinator"
            connector = build_connector(settings, CoordinatorFactory(runtime, name), root, environ, clock)
            bell = threading.Event()
            self._bells.append(bell)
            run = partial(self._run, connector, settings, environ, bell)
            # Daemons, because a call to the host may take minutes; a cycle cut short is repeated.
            self._threads.append(threading.Thread(target=run, name=f"host {name}", daemon=True))

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        for bell in self._bells:
            bell.set()
        for thread in self._threads:
            thread.join(1.0)

    def _run(
        self, connector: Connector, settings: Settings, environ: Mapping[str, str], bell: threading.Event
    ) -> None:
        while not self._stop.is_set():
            try:
                watch(connector, settings, environ, self._stop, bell, partial(_tell, settings.project))
            except (AstronousError, OSError, sqlite3.Error) as error:
                _log.error("the code host of %s: %s", settings.project, error)
                self._stop.wait(settings.poll)


def _tell(project: str, report: Report) -> None:
    for problem in report.problems:
        _log.warning("the code host of %s: %s", project, problem)
    if report.steps and not report.sent:
        _log.info("%s has %s write(s) for its code host; `send` is false", project, len(report.steps))


def _withdraw(change: Change, event: Event) -> None:
    row = change.connection.execute(
        "SELECT version FROM subjects WHERE id = ?", (f"{REQUEST}/{event.request}",)
    ).fetchone()
    intake.cancel_request(change, event.request, row["version"] if row else 0, event.reason)


def _read_answer(change: Change, event: Event) -> people.Answer:
    """Find the question about the commit that the person saw; without one `people` refuses the answer."""
    rows = change.connection.execute(
        "SELECT id, subject FROM questions WHERE basis = ? ORDER BY answer IS NOT NULL, asked_at DESC",
        (event.commit,),
    )
    question = next((row["id"] for row in rows if _name(row["subject"]) == event.request), event.request)
    return people.Answer(question, _ANSWERS[event.kind], event.person, event.commit, event.text)


def _name(subject: str) -> str:
    """Name a subject on the host. A request keeps its id; anything else says what it is."""
    kind, _, name = subject.partition("/")
    return name if kind == REQUEST else f"{kind}-{name}"


def _describe(connection: sqlite3.Connection, row: SubjectRow) -> Delivery:
    merged = connection.execute(
        "SELECT 1 FROM facts WHERE key = ? AND value = 'true'", (f"{row.id}/git.merged",)
    ).fetchone()
    ended = connection.execute("SELECT ended FROM subjects WHERE id = ?", (row.id,)).fetchone()["ended"]
    result = Result.PASSED if merged else Result.FAILED if ended else Result.PENDING
    reason = str(row.state.get("reason") or "")
    note = f"{row.stage}: {reason}" if reason else row.stage
    if not row.members:
        return Delivery(_name(row.id), str(row.state.get("title") or row.id), result, note)
    titles = {
        name: str(member.state.get("title") or name)
        for name, member in select_subjects(connection, [member["id"] for member in row.members]).items()
    }
    return Delivery(
        request=_name(row.id),
        title="; ".join(titles.values()),
        result=result,
        note=note,
        commit=row.commit,
        summary="\n".join(f"- `{name}`: {title}" for name, title in titles.items()),
        evidence=tuple(_read_evidence(connection, row)),
    )


def _read_evidence(connection: sqlite3.Connection, row: SubjectRow) -> Iterator[Evidence]:
    latest = {
        job["slot"]: job
        for job in connection.execute(
            "SELECT slot, status, cause, reason, (SELECT count(*) FROM evidence WHERE job_key = key) AS files "
            "FROM jobs WHERE subject = ? AND spec <> '' ORDER BY created_at, key",
            (row.id,),
        )
    }
    for slot, job in latest.items():
        result = Result.PASSED if job["cause"] == "ok" else Result.FAILED if job["cause"] else Result.PENDING
        files = f"{job['files']} file(s) in the factory" if job["files"] else ""
        yield Evidence(slot, result, " ".join(filter(None, (job["reason"], files))))

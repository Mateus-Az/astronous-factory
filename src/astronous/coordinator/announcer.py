"""Hands what waits for a person to `notices`, which tells each person once, by the channel they chose.

Runs beside the decisions and never in them: a slow or broken channel delays no work.
"""

import logging
import os
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path

from astronous.common.clock import Clock
from astronous.common.errors import AstronousError
from astronous.coordinator.queries import OPEN_QUESTIONS
from astronous.coordinator.runtime import Runtime
from astronous.observability.notices import Matter, load_settings, notify
from astronous.observability.notices.store import Layout

_log = logging.getLogger(__name__)
EVERY_S = 30.0
ALERT_AGE_S = 3600.0
"""An alert asks for no answer. It is told once within this time and never insisted on."""


class Announcer:
    def __init__(self, runtime: Runtime, home: Path, clock: Clock) -> None:
        """Read `notices.yaml`.

        Raises:
            ConfigError: The file has a mistake. Better now than a person who is never told.
        """
        self._runtime = runtime
        self._clock = clock
        self._layout = Layout(home / "notices")
        self._settings = load_settings({**os.environ, "ASTRONOUS_HOME": str(home)})

    @property
    def is_wanted(self) -> bool:
        return bool(self._settings.people)

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tell()
            except (AstronousError, OSError, sqlite3.Error) as error:
                _log.error("nobody could be told what waits: %s", error)
            stop.wait(EVERY_S)

    def tell(self) -> None:
        now = self._clock()
        with self._runtime.store.database.read() as connection:
            matters = read_matters(connection, self._runtime.active.configuration.people, now)
        report = notify(self._settings, self._layout, matters, now)
        for failure in report.failed:
            _log.warning("a notice was not delivered: %s", failure)


def read_matters(
    connection: sqlite3.Connection, people: Mapping[str, tuple[str, ...]], now: float
) -> list[Matter]:
    """Return every open question, and the alerts of the last hour. One that is answered is no longer here."""
    questions = connection.execute(
        "SELECT q.id, q.purpose AS purpose, q.text, q.asked_at AS since, "
        "coalesce((SELECT project FROM subjects WHERE id = q.subject), '') AS project "
        f"FROM (SELECT questions.* {OPEN_QUESTIONS}) AS q ORDER BY q.asked_at, q.id"
    ).fetchall()
    alerts = connection.execute(
        "SELECT action_key AS id, '' AS purpose, reason AS text, journal.at AS since, "
        "coalesce((SELECT project FROM subjects WHERE id = subject), '') AS project "
        "FROM decisions JOIN journal ON journal.id = journal_id WHERE journal_id > coalesce("
        "(SELECT id FROM journal WHERE at < ? ORDER BY id DESC LIMIT 1), 0) AND action_key LIKE subject || '/alert:%' "
        "ORDER BY journal_id, action_key",
        (now - ALERT_AGE_S,),
    ).fetchall()
    return [
        Matter(
            reason=row["id"],
            person=next(iter(people.get(row["purpose"] or "answer_request", ())), ""),
            project=row["project"],
            # LIMIT: only the first line, since what follows may be the output of a program.
            summary=row["text"].partition("\n")[0],
            urgent=False,
            since=row["since"],
        )
        for row in (*questions, *alerts)
    ]

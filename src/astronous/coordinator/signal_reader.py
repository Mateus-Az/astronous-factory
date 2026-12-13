"""Turns what `signals` left in its outbox into requests. The outbox is filled here and by `astronous signals ingest`."""

import logging
import os
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.files import read_json
from astronous.coordinator import intake
from astronous.coordinator.errors import RefusalError
from astronous.coordinator.repeat import repeat
from astronous.coordinator.rows import REQUEST, select_in
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.store import Change
from astronous.observability.signals import close, load_settings, poll
from astronous.observability.signals.model import OPEN
from astronous.observability.signals.store import Layout, load

_log = logging.getLogger(__name__)
EVERY_S = 60.0


class SignalReader:
    is_wanted = True
    """Somebody may call `astronous signals ingest` at any time; without that and without sources it only looks."""

    def __init__(self, runtime: Runtime, home: Path, clock: Clock) -> None:
        """Read `signals.yaml`.

        Raises:
            ConfigError: The file has a mistake.
        """
        self._runtime = runtime
        self._clock = clock
        self._layout = Layout(home / "signals")
        self._settings = load_settings({**os.environ, "ASTRONOUS_HOME": str(home)})

    def run(self, stop: threading.Event) -> None:
        repeat(self.read, EVERY_S, stop, "the signals could not be read")

    def read(self) -> None:
        """Read the sources that are due, take the outbox, and close the causes whose request is merged."""
        if self._settings.sources:
            for error in poll(self._settings, self._layout, self._clock()).errors:
                _log.warning("a source of signals failed: %s", error)
        if not self._layout.state.exists():
            return
        self._take_outbox()
        for request in self._merged():
            close(self._settings, self._layout, request, self._clock())

    def _take_outbox(self) -> None:
        # By name without the suffix, so that a request is opened before it is closed.
        for path in sorted(self._layout.outbox.glob("*.json"), key=lambda path: path.stem):
            try:
                self._carry_out(read_json(path))
            except RefusalError as error:
                if error.code == "queue_full":
                    _log.warning("%s; the signals wait", error)
                    return
                _log.warning("the signal %s was refused: %s", path.stem, error)
            path.unlink()

    def _carry_out(self, operation: Mapping[str, Any]) -> None:
        if operation["action"] == "open":
            names = ("project", "title", "text", "done_when", "priority", "request_id")
            intake.submit(self._runtime, {name: operation[name] for name in names})
        elif operation["action"] == "close":
            self._runtime.store.change_durably(lambda change: _cancel(change, operation))
        # LIMIT: a cause seen again is counted in the ledger of `signals` and not told to the request.

    def _merged(self) -> list[str]:
        """Only these: a person who cancelled a request does not want the same cause to open the next one."""
        cases = load(self._layout).cases.values()
        keys = [f"{REQUEST}/{case.request_id}/git.merged" for case in cases if case.status == OPEN]
        with self._runtime.store.database.read() as connection:
            found = [
                row["key"]
                for row in select_in(
                    connection, "SELECT key FROM facts WHERE value = 'true' AND key IN ({})", keys
                )
            ]
        return [key.split("/")[1] for key in found]


def _cancel(change: Change, operation: Mapping[str, Any]) -> None:
    row: sqlite3.Row | None = change.connection.execute(
        "SELECT version, batch, ended FROM subjects WHERE id = ?", (f"{REQUEST}/{operation['request_id']}",)
    ).fetchone()
    # In a batch the work is done and others are stacked on it; ended, there is nothing to stop.
    if row and not row["batch"] and not row["ended"]:
        intake.cancel_request(change, operation["request_id"], row["version"], operation["text"])

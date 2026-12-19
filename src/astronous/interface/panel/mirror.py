"""Follows the coordinator with one thread and keeps its answers in memory, so more open pages never mean more load.

The decisions say which requests to read again. When the totals still differ, or after a lost connection, everything
is read again.
"""

import itertools
import logging
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from astronous.common.clock import Clock
from astronous.common.errors import AstronousError
from astronous.interface.panel.activity import Activity
from astronous.interface.panel.coordinator import Coordinator, RefusedError
from astronous.interface.panel.index import RequestIndex

_log = logging.getLogger(__name__)
WAIT_S = 5.0
PAUSE_S = 1.0
RETRY_S = 2.0
FULL_READ_EVERY_S = 300.0
DRIFT_READ_EVERY_S = 10.0
MOST_SINGLE_READS = 50
RECENT_CYCLES = 200
MAX_PAGES = 1000


@dataclass(frozen=True)
class View:
    """One consistent picture. Never changed, only replaced."""

    index: RequestIndex
    status: Mapping[str, Any]
    questions: tuple[Mapping[str, Any], ...] = ()
    problem: str = "the panel is reading the factory for the first time"
    checked_at: float = 0.0
    revision: str = ""


class Mirror:
    def __init__(self, coordinator: Coordinator, final_stages: frozenset[str], clock: Clock) -> None:
        self.activity = Activity()
        self._coordinator = coordinator
        self._final = final_stages
        self._clock = clock
        self._changed = threading.Condition()
        self._numbers = itertools.count(1)
        # A page that outlives this process must not take an equal number for "nothing changed".
        self._boot = secrets.token_hex(4)
        self._view = View(RequestIndex((), final_stages), {}, revision=self._next_revision())
        self._cursor: int | None = None
        self._read_all_at = 0.0
        self._is_behind = False

    @property
    def view(self) -> View:
        return self._view

    def wait_for_change(self, seen: str, seconds: float) -> View:
        """Return as soon as the picture differs from the one `seen`, or when the time is over."""
        with self._changed:
            self._changed.wait_for(lambda: self._view.revision != seen, seconds)
            return self._view

    def forget_question(self, name: str) -> None:
        """Take an answered question away at once instead of with the next look."""
        with self._changed:
            view = self._view
            self._publish(
                replace(view, questions=tuple(item for item in view.questions if item.get("id") != name))
            )

    def follow(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.refresh(WAIT_S)
                pause = PAUSE_S
            except AstronousError as error:
                self._cursor = None
                self._publish(replace(self._view, problem=str(error)))
                pause = RETRY_S
            except Exception:
                _log.exception("the answer of the coordinator could not be used")
                self._cursor = None
                self._publish(
                    replace(self._view, problem="the coordinator sent an answer the panel cannot read")
                )
                pause = RETRY_S
            stop.wait(pause)

    def refresh(self, wait_s: float = 0.0) -> None:
        """Read what changed since the last time, and publish one new picture."""
        is_first = self._cursor is None
        if self._cursor is None:
            self._cursor = max(0, self._find_last_cycle() - RECENT_CYCLES)
            self.activity = Activity()
        events = self._read_events(0.0 if is_first else wait_s)
        status = self._coordinator.get("status")
        questions = tuple(self._coordinator.get("questions")["items"])
        index = self._read_all() if is_first else self._update(events, status)
        self._publish(View(index, status, questions, "", self._clock()))

    def _read_events(self, wait_s: float) -> list[dict[str, Any]]:
        """Read every decision at hand; wait only for the first one."""
        found: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            page = self._coordinator.get("events", after=self._cursor or 0, wait_s=0 if found else wait_s)
            found.extend(page["items"])
            if not page["items"]:
                break
            self._cursor = int(page["next"])
            if len(page["items"]) < 100:
                break
        self.activity.add(found)
        return found

    def _find_last_cycle(self) -> int:
        """Search the newest decision. The interface only reads forward, and the journal can hold weeks."""
        low, high = 0, 1
        while self._has_events(after=high):
            low, high = high, high * 2
        while low < high:
            middle = (low + high) // 2
            if self._has_events(after=middle):
                low = middle + 1
            else:
                high = middle
        return low

    def _has_events(self, after: int) -> bool:
        return bool(self._coordinator.get("events", after=after, wait_s=0)["items"])

    def _update(self, events: list[dict[str, Any]], status: Mapping[str, Any]) -> RequestIndex:
        index = self._view.index
        subjects = {str(event["subject"]) for event in events}
        names = sorted(name.removeprefix("request/") for name in subjects if name.startswith("request/"))
        if len(names) <= MOST_SINGLE_READS:
            changed = [self._read_one(name) for name in names]
            index = index.replace(item for item in changed if item) if names else index
        else:
            self._is_behind = True
        totals = {stage: total for stage, total in status["requests"].items() if total}
        if index.count_stages() != totals:
            self._is_behind = True
        age = self._clock() - self._read_all_at
        is_due = self._is_behind and age >= DRIFT_READ_EVERY_S
        return self._read_all() if is_due or age >= FULL_READ_EVERY_S else index

    def _read_one(self, name: str) -> dict[str, Any] | None:
        try:
            found = self._coordinator.get("requests", name)
        except RefusedError as error:
            if error.status != 404:
                raise
            self._is_behind = True
            return None
        wanted = ("id", "project", "title", "stage", "priority", "since", "reason")
        return {key: found.get(key) for key in wanted}

    def _read_all(self) -> RequestIndex:
        self._read_all_at, self._is_behind = self._clock(), False
        items: list[dict[str, Any]] = []
        after: str | None = ""
        for _ in range(MAX_PAGES):
            page = self._coordinator.get("requests", after=after or "")
            items.extend(page["items"])
            after = page.get("next")
            if not after:
                break
        return RequestIndex(items, self._final)

    def _publish(self, view: View) -> None:
        with self._changed:
            is_same = _visible(view) == _visible(self._view)
            revision = self._view.revision if is_same else self._next_revision()
            self._view = replace(view, revision=revision)
            self._changed.notify_all()

    def _next_revision(self) -> str:
        return f"{self._boot}-{next(self._numbers)}"


def _visible(view: View) -> tuple[Any, ...]:
    """Leave out what changes with every heartbeat and tells a person nothing."""
    status = {key: value for key, value in view.status.items() if key != "now"}
    status["machines"] = [
        {key: value for key, value in machine.items() if key not in ("seen_at", "free")}
        for machine in view.status.get("machines") or []
    ]
    return status, view.questions, view.problem, view.index


def read_report(coordinator: Coordinator, name: str) -> dict[str, Any] | None:
    """Return an optional report, or nothing when this coordinator does not offer it."""
    try:
        return coordinator.get("reports", name)
    except RefusedError as error:
        if error.status == 404:
            return None
        raise

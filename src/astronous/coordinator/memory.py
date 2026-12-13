"""What the cycle remembers between runs: who is due, who waits for a place, and what is in use.

Other threads only leave changes in the inbox; the cycle thread reads them. Everything here can be rebuilt from the
tables, and is rebuilt at every start.
"""

import json
import sqlite3
import threading
from collections import deque

from astronous.coordinator.capacity import Pools
from astronous.coordinator.fairness import Candidate
from astronous.coordinator.rows import SubjectRow, select_open_requests
from astronous.coordinator.snapshot import RecentWork
from astronous.coordinator.store import Change
from astronous.coordinator.waiting import Waiter, WaitingList
from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import LIMIT, OFFERS
from astronous.engine.schedule import Schedule
from astronous.engine.situation import AREA, OPEN_REQUESTS
from astronous.engine.subjects import Subject

_PLACES = (f"{OFFERS}/", f"{LIMIT}/")
_POOLS = (f"{OFFERS}/", f"{LIMIT}/{OPEN_REQUESTS}")


class Memory:
    def __init__(self) -> None:
        self.pools = Pools()
        self.waiting = WaitingList()
        self.recent = RecentWork()
        self.reasons: dict[str, str] = {}
        """Last recorded reason of each wait."""
        self._schedule = Schedule()
        self._inbox: deque[Change] = deque()
        self._news = threading.Event()

    def rebuild(self, connection: sqlite3.Connection) -> None:
        """Fill the pools from the open jobs and requests, and make every open subject due once."""
        for row in connection.execute("SELECT key, uses FROM jobs WHERE status IN ('queued', 'leased')"):
            self.pools.take(row["key"], json.loads(row["uses"]))
        for request, holds in select_open_requests(connection).items():
            self.pools.take(request, holds)
        self._schedule.add(
            [row["id"] for row in connection.execute("SELECT id FROM subjects WHERE ended = 0 ORDER BY id")]
        )

    def learn(self, change: Change) -> None:
        """Take note of a committed change. Called by the writer thread."""
        # Places are counted at once, because the next decision must not give them away again.
        for job, uses in change.taken.items():
            self.pools.take(job, uses)
        for job in change.released:
            self.pools.release(job)
        if change.due or change.facts or change.released:
            self._inbox.append(change)
            self._news.set()

    def add(self, subjects: list[str]) -> None:
        """Make subjects due. Called by the cycle thread."""
        self._schedule.add(subjects)

    def wait_for_news(self, seconds: float) -> None:
        self._news.wait(seconds)
        self._news.clear()

    def wake(self) -> None:
        self._news.set()

    def take_due(self, now: float, limit: int) -> list[str]:
        """Return the subjects whose turn came: something they wait for changed, or the time did."""
        while self._inbox:
            change = self._inbox.popleft()
            self._schedule.changed(key for key in change.facts if not key.startswith(_PLACES))
            self._schedule.add(sorted(change.due))
            if change.released or any(key.startswith(_PLACES) for key in change.facts):
                self.waiting.reopen()
        due = list(self._schedule.due(now, limit))
        for subject in due:
            self.waiting.remove(subject)
        return due

    def wait(self, subject: Subject, row: SubjectRow | None, candidate: Candidate, action: Action) -> None:
        """Leave a subject alone until its time, a change it named, or a place."""
        places = frozenset(key for key in action.wake_on if key.startswith(_PLACES))
        events = [key for key in action.wake_on if key not in places]
        if row:
            # A dependency says nothing to who depends on it; it only ends.
            events += [f"{name}/ended" for name in row.state.get("depends_on", ())]
        self._schedule.wait(subject, _with_events(action, tuple(events)))
        if places:
            areas = frozenset(
                key.removeprefix(f"{LIMIT}/") for key in places if key.startswith(f"{LIMIT}/{AREA}")
            )
            pools = frozenset(key for key in places if key.startswith(_POOLS))
            self.waiting.add(Waiter(candidate, pools, areas))

    def park(self, subject: str, until: float) -> None:
        """Leave a subject alone until a time, whatever happens to it."""
        kind, _, name = subject.partition("/")
        self._schedule.wait(
            Subject(kind, name, ""), Action(subject, ActionKind.WAIT, subject, "", check_at=until)
        )

    def forget(self, subject: str) -> None:
        self.waiting.remove(subject)
        self.reasons.pop(subject, None)


def _with_events(action: Action, events: tuple[str, ...]) -> Action:
    return Action(
        action.key, action.kind, action.subject, action.rule, check_at=action.check_at, wake_on=events
    )

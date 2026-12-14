"""What really happened in a load run, seen from outside the coordinator: who ran what and when, and what each remote has.

The coordinator is judged against this and never sees it.
"""

import hashlib
import threading
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


def make_commit(*parts: str) -> str:
    return hashlib.sha1("/".join(parts).encode(), usedforsecurity=False).hexdigest()


@dataclass
class Remote:
    """The target branch of one project."""

    tip: str
    merged: set[str] = field(default_factory=set)
    landed: Counter[str] = field(default_factory=Counter)
    """Request to how many times it was merged."""


class Remotes:
    """Pretend Git. It has the methods the worker's `RepositoryWatch` uses, and a merge that checks the base."""

    def __init__(self, urls: Sequence[str]) -> None:
        self._lock = threading.Lock()
        self._remotes = {url: Remote(make_commit(url)) for url in urls}

    def get(self, url: str) -> "RemoteView":
        return RemoteView(self._remotes[url], self._lock)

    def merge(self, place: Mapping[str, str], members: Sequence[Mapping[str, Any]]) -> bool:
        """Advance the branch if it still is where the batch was built; a push refuses the same way."""
        remote, commit = self._remotes[place["repository"]], place["start_commit"]
        with self._lock:
            if commit in remote.merged:
                return True
            if remote.tip != place["expected_base"]:
                return False
            remote.tip = commit
            remote.merged |= {commit, *(str(member["commit"]) for member in members)}
            remote.landed.update(str(member["id"]) for member in members)
            return True

    def landed(self) -> Counter[str]:
        with self._lock:
            return sum((remote.landed for remote in self._remotes.values()), Counter())


@dataclass(frozen=True)
class RemoteView:
    remote: Remote
    lock: threading.Lock

    def remote_tip(self, _branch: str) -> str:
        with self.lock:
            return self.remote.tip

    def require(self, _commits: Sequence[str]) -> None:
        """Every commit is there: nothing has to be fetched."""

    def is_ancestor(self, commit: str, _base: str) -> bool:
        with self.lock:
            return commit in self.remote.merged


@dataclass(frozen=True)
class Attempt:
    work: str
    """The same for every try of one piece of work: subject and slot."""
    token: str
    is_agent: bool


class Witness:
    """Sees every simulated attempt begin and end, on every machine, whatever the coordinator believes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, Attempt] = {}
        self._works: Counter[str] = Counter()
        self._agents = 0
        self.overlaps: list[str] = []
        """Work that ran twice at the same time."""
        self.started = 0
        self.died = 0
        self.agents_at_once: list[tuple[float, int]] = []
        self.refills: list[tuple[float, float]] = []
        """When an agent started in a place that another one had left, and how long the place was empty."""

    def begin(self, attempt: Attempt) -> None:
        with self._lock:
            self.started += 1
            self._works[attempt.work] += 1
            if self._works[attempt.work] > 1:
                self.overlaps.append(attempt.work)
            self._running[attempt.token] = attempt
            self._count(attempt, 1)

    def end(self, token: str, has_died: bool = False) -> None:
        with self._lock:
            attempt = self._running.pop(token)
            self._works[attempt.work] -= 1
            self.died += has_died
            self._count(attempt, -1)

    def refilled(self, empty_for: float) -> None:
        with self._lock:
            self.refills.append((time.time(), empty_for))

    def _count(self, attempt: Attempt, change: int) -> None:
        if attempt.is_agent:
            self._agents += change
            self.agents_at_once.append((time.time(), self._agents))

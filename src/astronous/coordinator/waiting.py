"""The subjects that wait for a place, so that a freed place wakes a few of them and not all.

Lives in memory and belongs to the cycle thread. It does not know whether a place suits a subject; the engine does.
"""

import heapq
import itertools
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from astronous.coordinator.fairness import Candidate, Share, Turn, take_turns


@dataclass(frozen=True)
class Waiter:
    candidate: Candidate
    pools: frozenset[str]
    """Keys of the offers it waits for, such as `offers/builder/web-shop/ui`, and `limit/open_requests:web-shop` when it
    also needs room there to start."""
    areas: frozenset[str] = frozenset()
    """Resources that only one job may hold, and that it needs."""


class Places(Protocol):
    """What is free in one cycle, as far as it can be told without asking the engine."""

    def are_open(self, pools: frozenset[str]) -> bool:
        """Tell whether somebody who waits for these offers could still get a place."""

    def reserve(self, waiter: Waiter) -> bool:
        """Set a place aside for a waiter; False when an area it needs is busy."""


_Entry = tuple[Turn, int, str]
"""Position, ticket and subject. Only the last ticket of a subject counts."""


@dataclass
class _Queue:
    """Those of one project that wait for the same offers."""

    pools: frozenset[str]
    fresh: list[_Entry] = field(default_factory=list)
    """Not asked since the last time something was freed; the first in turn on top."""
    asked: list[_Entry] = field(default_factory=list)


class WaitingList:
    def __init__(self) -> None:
        self._waiters: dict[str, tuple[int, Waiter]] = {}
        self._queues: dict[tuple[bool, str], dict[frozenset[str], _Queue]] = {}
        """By work in progress or not, and project."""
        self._tickets = itertools.count()

    def __len__(self) -> int:
        return len(self._waiters)

    def add(self, waiter: Waiter) -> None:
        """Let a subject wait. It just asked, so it is not asked again before something is freed."""
        candidate, ticket = waiter.candidate, next(self._tickets)
        self._waiters[candidate.subject] = (ticket, waiter)
        queues = self._queues.setdefault((candidate.in_progress, candidate.project), {})
        queue = queues.setdefault(waiter.pools, _Queue(waiter.pools))
        queue.asked.append((candidate.turn, ticket, candidate.subject))

    def remove(self, subject: str) -> None:
        # Its entry stays in the queue and is dropped when it is reached.
        self._waiters.pop(subject, None)

    def reopen(self) -> None:
        """Something was freed: everybody may be asked again."""
        for queues in self._queues.values():
            for queue in queues.values():
                for entry in queue.asked:
                    if self._is_current(entry):
                        heapq.heappush(queue.fresh, entry)
                queue.asked.clear()

    def take(self, count: int, shares: Mapping[str, Share], places: Places) -> list[str]:
        """Remove and return up to `count` subjects, in fair order, that were not asked yet and could be placed."""
        taken: list[str] = []
        for in_progress in (True, False):
            readers = {
                project: self._read(list(queues.values()), places)
                for (progress, project), queues in sorted(self._queues.items(), key=lambda item: item[0])
                if progress is in_progress
            }
            turns = take_turns(readers, shares)
            while len(taken) < count and (candidate := next(turns, None)):
                taken.append(candidate.subject)
                self.remove(candidate.subject)
        return taken

    def _read(self, queues: list[_Queue], places: Places) -> Iterator[Candidate]:
        """Yield who could be placed. A queue whose offers are full is left as it is, however long it is."""
        while ready := [
            queue for queue in queues if self._has_current(queue) and places.are_open(queue.pools)
        ]:
            queue = min(ready, key=lambda queue: queue.fresh[0])
            entry = heapq.heappop(queue.fresh)
            waiter = self._waiters[entry[2]][1]
            if places.reserve(waiter):
                yield waiter.candidate
            else:
                queue.asked.append(entry)

    def _has_current(self, queue: _Queue) -> bool:
        while queue.fresh and not self._is_current(queue.fresh[0]):
            heapq.heappop(queue.fresh)
        return bool(queue.fresh)

    def _is_current(self, entry: _Entry) -> bool:
        waiter = self._waiters.get(entry[2])
        return waiter is not None and waiter[0] == entry[1]

"""The subjects that wait for a place, so that a freed place wakes a few of them and not all.

Lives in memory and belongs to the cycle thread. It does not know whether a place suits a subject; the engine does.
"""

import heapq
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field

from astronous.coordinator.fairness import Candidate, Share, Turn, take_turns


@dataclass(frozen=True)
class Waiter:
    candidate: Candidate
    pools: frozenset[str]
    """Keys of the offers it waits for, such as `offers/builder/web-shop/ui`."""
    areas: frozenset[str] = frozenset()
    """Resources that only one job may hold, and that it needs."""


@dataclass
class _Queue:
    """One project, work in progress or not. `fresh` was not asked since the last time something was freed."""

    fresh: list[tuple[Turn, str]] = field(default_factory=list)
    asked: list[tuple[Turn, str]] = field(default_factory=list)


class WaitingList:
    def __init__(self) -> None:
        self._waiters: dict[str, Waiter] = {}
        self._queues: dict[tuple[bool, str], _Queue] = {}

    def __len__(self) -> int:
        return len(self._waiters)

    def get(self, subject: str) -> Waiter | None:
        return self._waiters.get(subject)

    def add(self, waiter: Waiter) -> None:
        """Let a subject wait. It just asked, so it is not asked again before something is freed."""
        candidate = waiter.candidate
        self._waiters[candidate.subject] = waiter
        queue = self._queues.setdefault((candidate.in_progress, candidate.project), _Queue())
        queue.asked.append((candidate.turn, candidate.subject))

    def remove(self, subject: str) -> None:
        # Its entry stays in the queue and is dropped when it is reached.
        self._waiters.pop(subject, None)

    def reopen(self) -> None:
        """Something was freed: everybody may be asked again."""
        for queue in self._queues.values():
            for entry in queue.asked:
                heapq.heappush(queue.fresh, entry)
            queue.asked.clear()

    def take(self, count: int, shares: Mapping[str, Share], can_place: Callable[[Waiter], bool]) -> list[str]:
        """Remove and return up to `count` subjects, in fair order, that were not asked yet and could be placed."""
        taken: list[str] = []
        for in_progress in (True, False):
            queues = {
                project: self._read(queue, can_place)
                for (progress, project), queue in sorted(self._queues.items())
                if progress is in_progress
            }
            turns = take_turns(queues, shares)
            while len(taken) < count and (candidate := next(turns, None)):
                taken.append(candidate.subject)
                self.remove(candidate.subject)
        return taken

    def _read(self, queue: _Queue, can_place: Callable[[Waiter], bool]) -> Iterator[Candidate]:
        seen: set[str] = set()
        while queue.fresh:
            turn, subject = heapq.heappop(queue.fresh)
            waiter = self._waiters.get(subject)
            # Two entries of one subject are possible when it left and came back.
            if not waiter or waiter.candidate.turn != turn or subject in seen:
                continue
            seen.add(subject)
            if can_place(waiter):
                yield waiter.candidate
            else:
                queue.asked.append((turn, subject))

    def oldest(self) -> float | None:
        """Return since when the one that waits longest is waiting."""
        return min((waiter.candidate.since for waiter in self._waiters.values()), default=None)

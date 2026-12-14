"""Which subjects to look at now, so that the cost of a cycle follows what changed and not how many there are.

Lives in memory: after a restart every open subject is due once. Use it from the thread that runs the engine.
"""

import heapq
import math
from bisect import bisect_right, insort
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from astronous.engine.actions import Action
from astronous.engine.facts import LIMIT, OFFERS
from astronous.engine.subjects import Order, Subject

POOLS = (f"{OFFERS}/", f"{LIMIT}/")
"""Keys about places. Everybody waits for them, so a free one wakes the first in order, not all."""
_START: Order = (-(2**63), False, 0.0, "")


@dataclass
class _Pool:
    waiting: list[Order] = field(default_factory=list)
    free: float = 0
    """Places that may still be given; the search goes on until they are taken or everybody was asked."""
    asked: Order = _START


class Schedule:
    def __init__(self, candidates: int = 50) -> None:
        """`candidates` is how many subjects one free place wakes per cycle."""
        self._candidates = candidates
        self._due: dict[str, None] = {}
        self._times: list[tuple[float, str]] = []
        self._check_at: dict[str, float] = {}
        self._watchers: dict[str, set[str]] = {}
        self._watched: dict[str, tuple[str, ...]] = {}
        self._orders: dict[str, Order] = {}
        self._pools: dict[str, _Pool] = {}
        self._open_pools: set[str] = set()
        self._last_look = -math.inf

    def add(self, subjects: Iterable[str]) -> None:
        """Make subjects due in the next cycle."""
        self._due.update(dict.fromkeys(subjects))

    def wait(self, subject: Subject, action: Action) -> None:
        """Leave a subject alone until the time or one of the changes its `wait` names."""
        self._forget(subject.key)
        if action.check_at:
            self._check_at[subject.key] = action.check_at
            heapq.heappush(self._times, (action.check_at, subject.key))
        self._watched[subject.key] = action.wake_on
        self._orders[subject.key] = subject.order
        for key in action.wake_on:
            if key.startswith(POOLS):
                insort(self._pools.setdefault(key, _Pool()).waiting, subject.order)
            else:
                self._watchers.setdefault(key, set()).add(subject.key)

    def changed(self, fact_keys: Iterable[str]) -> None:
        """Wake whoever waits for these facts. A changed pool is offered to everybody, a few per cycle."""
        for key in sorted(fact_keys):
            if key.startswith(POOLS):
                self._open(key, math.inf)
            else:
                self.add(sorted(self._watchers.get(key, ())))

    def freed(self, uses: Mapping[str, int]) -> None:
        for resource, count in uses.items():
            self._open(f"{LIMIT}/{resource}", count)

    def taken(self, uses: Mapping[str, int]) -> None:
        for resource, count in uses.items():
            pool = self._pools.get(f"{LIMIT}/{resource}")
            if pool:
                pool.free -= count

    def due(self, now: float, limit: int) -> tuple[str, ...]:
        """Take up to `limit` subjects whose turn came; the others stay due."""
        self._ring(now)
        self._offer_pools()
        taken = tuple(key for key, _ in zip(self._due, range(limit), strict=False))
        for key in taken:
            del self._due[key]
            self._forget(key)
        return taken

    def _open(self, key: str, count: float) -> None:
        pool = self._pools.get(key)
        if pool:
            pool.free = max(pool.free, 0) + count
            pool.asked = _START
            self._open_pools.add(key)

    def _ring(self, now: float) -> None:
        if now < self._last_look:
            # The clock was set back; without this, everybody would sleep until it catches up.
            self.add(self._check_at)
        self._last_look = now
        while self._times and self._times[0][0] <= now:
            time, subject = heapq.heappop(self._times)
            # An entry of an earlier wait stays in the heap; only the present one counts.
            if self._check_at.get(subject) == time:
                self.add([subject])

    def _offer_pools(self) -> None:
        for key in sorted(self._open_pools):
            pool = self._pools.get(key, _Pool())
            start = bisect_right(pool.waiting, pool.asked)
            candidates = pool.waiting[start : start + self._candidates]
            if pool.free <= 0 or not candidates:
                self._open_pools.discard(key)
                pool.free = 0
                continue
            pool.asked = candidates[-1]
            self.add(order[-1] for order in candidates)

    def _forget(self, subject: str) -> None:
        order = self._orders.pop(subject, None)
        self._check_at.pop(subject, None)
        for key in self._watched.pop(subject, ()):
            if key.startswith(POOLS):
                pool = self._pools.get(key)
                if pool and order:
                    del pool.waiting[bisect_right(pool.waiting, order) - 1]
                if pool and not pool.waiting and key not in self._open_pools:
                    del self._pools[key]
            else:
                watchers = self._watchers.get(key, set())
                watchers.discard(subject)
                if not watchers:
                    self._watchers.pop(key, None)

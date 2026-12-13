"""How many waiting subjects are worth asking in one cycle. Asks nobody: the engine decides who gets which place.

Projects share machines and accounts, so one free place must not wake somebody in each of them.
"""

from collections.abc import Callable, Mapping

from astronous.coordinator.waiting import Waiter
from astronous.engine.facts import Fact

HasRoom = Callable[[Mapping[str, int], Mapping[str, int]], bool]
"""Whether some uses fit beside what is in use."""
ASKED_PER_PLACE = 2
"""The first one asked may not take it, for example because it has to stay with its account."""


class FreePlaces:
    """Counts what would be in use if everybody asked so far took the best place that is left."""

    def __init__(self, used: Mapping[str, int], offer: Callable[[str], Fact], has_room: HasRoom) -> None:
        self._used = used
        self._offer = offer
        self._has_room = has_room
        self._expected = [dict(used) for _ in range(ASKED_PER_PLACE)]
        self._uses: dict[str, list[Mapping[str, int]]] = {}
        self._full: set[str] = set()

    def are_open(self, pools: frozenset[str]) -> bool:
        return any(self._find(pool) for pool in pools)

    def reserve(self, waiter: Waiter) -> bool:
        if any(self._used.get(area, 0) for area in waiter.areas):
            return False
        found = next((place for pool in sorted(waiter.pools) if (place := self._find(pool))), None)
        if found:
            expected, uses = found
            for resource, count in uses.items():
                expected[resource] = expected.get(resource, 0) + count
        return found is not None

    def _find(self, pool: str) -> tuple[dict[str, int], Mapping[str, int]] | None:
        if pool in self._full:
            return None
        if pool not in self._uses:
            offers = self._offer(pool).value
            self._uses[pool] = [offer["uses"] for offer in offers] if isinstance(offers, list) else []
        for expected in self._expected:
            for uses in self._uses[pool]:
                if self._has_room(uses, expected):
                    return expected, uses
        self._full.add(pool)
        return None

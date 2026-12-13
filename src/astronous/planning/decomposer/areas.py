"""Finds queued tasks whose file areas overlap a slice's, without comparing every pair."""

import bisect
from collections.abc import Iterable


class AreaIndex:
    """Owners of path prefixes. Two prefixes overlap when they are equal or one contains the other."""

    def __init__(self, owners: Iterable[tuple[str, Iterable[str]]]) -> None:
        self._owners_by_area: dict[str, list[str]] = {}
        for owner, areas in owners:
            for area in areas:
                self._owners_by_area.setdefault(area.rstrip("/"), []).append(owner)
        self._sorted_areas = sorted(self._owners_by_area)

    def overlapping(self, areas: Iterable[str]) -> set[str]:
        """Return every owner that holds a prefix overlapping any of `areas`."""
        found: set[str] = set()
        for area in (entry.rstrip("/") for entry in areas):
            for candidate in (*_ancestors(area), area):
                found.update(self._owners_by_area.get(candidate, ()))
            found.update(self._inside(area))
        return found

    def _inside(self, area: str) -> Iterable[str]:
        start = area + "/"
        position = bisect.bisect_left(self._sorted_areas, start)
        while position < len(self._sorted_areas) and self._sorted_areas[position].startswith(start):
            yield from self._owners_by_area[self._sorted_areas[position]]
            position += 1


def _ancestors(area: str) -> list[str]:
    return [area[:index] for index, char in enumerate(area) if char == "/" and index > 0]

"""Finds queued tasks whose file areas overlap a slice's, without comparing every pair."""

import bisect
import os
import posixpath
from collections.abc import Iterable

from astronous.common.paths import with_slashes

REPOSITORY_ROOT = "."


def normalize_area(area: str) -> str:
    """Spell a path prefix one way: `/` between names, no `./`, no doubled or trailing slash, no `x/..`."""
    return posixpath.normpath(with_slashes(area)) if area else area


def stays_inside_repository(area: str) -> bool:
    """True for a relative prefix below the root; false for the root itself, an absolute path or a `..` escape."""
    normalized = normalize_area(area)
    return (
        bool(normalized)
        and normalized != REPOSITORY_ROOT
        and not normalized.startswith(("/", "../"))
        and normalized != ".."
        and not os.path.splitdrive(normalized)[0]
    )


class AreaIndex:
    """Owners of path prefixes. Two prefixes overlap when they are equal or one contains the other."""

    def __init__(self, owners: Iterable[tuple[str, Iterable[str]]]) -> None:
        self._owners_by_area: dict[str, list[str]] = {}
        for owner, areas in owners:
            for area in areas:
                self._owners_by_area.setdefault(normalize_area(area), []).append(owner)
        self._sorted_areas = sorted(self._owners_by_area)

    def overlapping(self, areas: Iterable[str]) -> set[str]:
        """Return every owner that holds a prefix overlapping any of `areas`."""
        found = set(self._owners_by_area.get(REPOSITORY_ROOT, ()))
        for area in (normalize_area(entry) for entry in areas):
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

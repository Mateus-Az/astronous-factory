"""Measures how much a run writes, at a cost that stays a small share of the time."""

import os
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path

from astronous.safety.sandbox.model import Limits
from astronous.safety.sandbox.system import entry_size, entry_stat, is_folder

FIRST_INTERVAL = 2.0
REST_PER_SCAN = 50
"""A scan that took one second is followed by this many seconds of rest, so scans cost at most 2% of one core."""
NEW_ENTRIES_LIMIT = 1_000_000


class DiskWatch:
    def __init__(self, paths: Iterable[Path], limits: Limits, clock: Callable[[], float]) -> None:
        self._paths = tuple(path for path in paths if path.is_dir())
        self._limits = limits
        self._clock = clock
        self._first = (0, 0)
        self._first = self._measure(None)
        self._rest(clock())

    def exceeded(self) -> bool:
        """Tell whether the run wrote too much, or the disk of a writable path is almost full."""
        if any(_free(path) < self._limits.keep_free for path in self._paths):
            return True
        started = self._clock()
        if started < self._next:
            return False
        limit = (self._first[0] + self._limits.disk, self._first[1] + NEW_ENTRIES_LIMIT)
        size, entries = self._measure(limit)
        self._rest(started)
        return size > limit[0] or entries > limit[1]

    def _rest(self, started: float) -> None:
        now = self._clock()
        self._next = now + max(FIRST_INTERVAL, (now - started) * REST_PER_SCAN)

    def _measure(self, limit: tuple[int, int] | None) -> tuple[int, int]:
        """Add up allocated blocks without following links. A limit ends the walk as soon as it is passed."""
        size = entries = 0
        counted: set[tuple[int, int]] = set()
        folders = [str(path) for path in self._paths]
        while folders:
            for status, path in _list(folders.pop()):
                entries += 1
                if is_folder(status):
                    folders.append(path)
                elif status.st_nlink > 1:
                    if (status.st_dev, status.st_ino) in counted:
                        continue
                    counted.add((status.st_dev, status.st_ino))
                size += entry_size(status)
                if limit and (size > limit[0] or entries > limit[1]):
                    return size, entries
        return size, entries


def _list(folder: str) -> list[tuple[os.stat_result, str]]:
    """Return the entries of a folder that still exist; the command changes them while they are read."""
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    found.append((entry_stat(entry), entry.path))
                except OSError:
                    continue
    except OSError:
        return found
    return found


def _free(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 1 << 62

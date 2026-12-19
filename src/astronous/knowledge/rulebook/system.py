"""Operating-system differences for the rulebook: links, files that somebody else has open, and how a script starts."""

import errno
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TypeVar

_Result = TypeVar("_Result")

if sys.platform == "win32":
    import time

    _FREE_WITHIN_S = 2.0
    _RETRY_S = 0.01
    _POINTS_ELSEWHERE = 0x20000000
    """The bit of a reparse tag that says it names another place. A file that a cloud folder keeps has a tag without it."""

    SCRIPT_VARIABLES = {"PYTHONUTF8": "1"}
    """A check or a script in Python would write in the old code page of the machine, and fail on a letter outside it."""

    def is_link(path: Path) -> bool:
        """Tell whether a path is a symbolic link or a junction, which needs no privilege to create."""
        try:
            return bool(os.lstat(path).st_reparse_tag & _POINTS_ELSEWHERE)
        except OSError:
            return False

    def when_free(act: Callable[[], _Result]) -> _Result:
        """Act on a file, again for a moment when refused: Windows replaces, moves and deletes none that is open.

        Raises:
            PermissionError: It was still refused at the end, so something else than a short look keeps it.
        """
        end = time.monotonic() + _FREE_WITHIN_S
        while True:
            try:
                return act()
            except PermissionError:
                if time.monotonic() >= end:
                    raise
            time.sleep(_RETRY_S)

    def open_plain(path: Path) -> int:
        """Open a file for reading, refusing a link. A file that is being replaced is opened when that is done."""
        return when_free(lambda: _open_once(path))

    def _open_once(path: Path) -> int:
        before = os.lstat(path)
        if before.st_reparse_tag & _POINTS_ELSEWHERE:
            raise OSError(errno.ELOOP, "is a symbolic link")
        if stat.S_ISDIR(before.st_mode):
            raise OSError(errno.EISDIR, "it is not a regular file")
        descriptor = os.open(path, os.O_RDONLY | os.O_BINARY)
        # Windows has no O_NOFOLLOW: a link put there after the first look opens another file.
        if os.fstat(descriptor).st_ino != before.st_ino:
            os.close(descriptor)
            raise PermissionError(errno.EACCES, "it was replaced while it was opened")
        return descriptor

    def script_command(script: Path, arguments: Sequence[str]) -> list[str]:
        """Return how to run a skill script. Windows reads no `#!` line, so a Python script gets this Python."""
        if script.suffix.lower() == ".py":
            return [sys.executable, str(script), *arguments]
        return [str(script), *arguments]

else:
    SCRIPT_VARIABLES: dict[str, str] = {}

    def is_link(path: Path) -> bool:
        """Tell whether a path is a symbolic link."""
        return path.is_symlink()

    def when_free(act: Callable[[], _Result]) -> _Result:
        """Act on a file. Here an open file can be replaced, moved and deleted, so there is nothing to wait for."""
        return act()

    def open_plain(path: Path) -> int:
        """Open a file without following a symbolic link and without blocking on a named pipe."""
        # Without O_NONBLOCK a named pipe would stop the reader forever.
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)

    def script_command(script: Path, arguments: Sequence[str]) -> list[str]:
        """Return the argument list to run a skill script."""
        return [str(script), *arguments]

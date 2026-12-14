"""Whole-file locks that the system releases when their holder dies, on POSIX and on Windows."""

import sys
import time
from typing import IO, Any

if sys.platform == "win32":
    import msvcrt

    _LOCKED_BYTE = 1 << 62
    """Far past any content: Windows locks a range, and a lock over the content would stop its readers."""
    _RETRY_S = 0.01

    def lock(stream: IO[Any]) -> None:
        """Wait until this stream holds the lock of its file."""
        while True:
            try:
                return try_lock(stream)
            except BlockingIOError:
                time.sleep(_RETRY_S)

    def try_lock(stream: IO[Any]) -> None:
        """Take the lock of the file now.

        Raises:
            BlockingIOError: Another holder has it.
        """
        _at_locked_byte(stream, msvcrt.LK_NBLCK)

    def unlock(stream: IO[Any]) -> None:
        _at_locked_byte(stream, msvcrt.LK_UNLCK)

    def _at_locked_byte(stream: IO[Any], mode: int) -> None:
        import os

        descriptor = stream.fileno()
        position = os.lseek(descriptor, 0, os.SEEK_CUR)
        os.lseek(descriptor, _LOCKED_BYTE, os.SEEK_SET)
        try:
            msvcrt.locking(descriptor, mode, 1)
        except PermissionError as error:
            raise BlockingIOError(error.errno, "the file is locked") from error
        finally:
            os.lseek(descriptor, position, os.SEEK_SET)

else:
    import fcntl

    def lock(stream: IO[Any]) -> None:
        """Wait until this stream holds the lock of its file."""
        fcntl.flock(stream, fcntl.LOCK_EX)

    def try_lock(stream: IO[Any]) -> None:
        """Take the lock of the file now.

        Raises:
            BlockingIOError: Another holder has it.
        """
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def unlock(stream: IO[Any]) -> None:
        fcntl.flock(stream, fcntl.LOCK_UN)

"""Tells a machine without room from any other failure, so that such a job means "not now" and costs no try.

It frees no space and chooses no other machine.
"""

import errno
import shutil

from astronous.execution.workspaces import NoRoomError

_WAIT_S = 300.0
_FULL_DISK = (f"[Errno {errno.ENOSPC}]", "[WinError 112]", "[WinError 39]")
"""How Python writes a disk without room on each system."""


def wait_for_room(error: BaseException) -> float | None:
    """Return the seconds to wait before the job is tried again, or None when room is not what failed."""
    return _WAIT_S if _lacks_room(error) else None


def _lacks_room(error: BaseException | None) -> bool:
    if error is None:
        return False
    if isinstance(error, NoRoomError) or (isinstance(error, OSError) and error.errno == errno.ENOSPC):
        return True
    # A copy of a tree collects the failures of its files as text and keeps no number.
    if isinstance(error, shutil.Error):
        return any(text in str(error) for text in _FULL_DISK)
    return _lacks_room(error.__cause__)

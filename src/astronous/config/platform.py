"""What the command line, the configuration and the panel do differently on Windows, so that their logic does not ask.

It does not start programs: `common.groups` does, and finds them too.
"""

import signal
import sys
import threading
from types import FrameType

IS_WINDOWS = sys.platform == "win32"
ALLOW_REUSE_ADDRESS = not IS_WINDOWS
"""On Windows this option lets a second server take a port in use; on POSIX only one that was just closed."""
_SIGNAL_CHECK_S = 0.2


class _WindowsEvent(threading.Event):
    """An event whose wait without a limit lets signal handlers run: on Windows, a lock keeps them waiting for ever."""

    def wait(self, timeout: float | None = None) -> bool:
        if timeout is not None:
            return super().wait(timeout)
        while not super().wait(_SIGNAL_CHECK_S):
            pass
        return True


def stop_on_interrupt() -> threading.Event:
    """Return an event that a first interrupt sets, so that the process can finish what it is writing.

    SIGINT and SIGTERM on POSIX; Ctrl+C and Ctrl+Break on Windows, which never delivers SIGTERM.
    """
    stop = _WindowsEvent() if IS_WINDOWS else threading.Event()

    def request_stop(_signal: int, _frame: FrameType | None) -> None:
        stop.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if number := getattr(signal, name, None):
            signal.signal(number, request_stop)
    return stop

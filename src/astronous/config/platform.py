"""What the command line, the configuration and the panel do differently on Windows, so that their logic does not ask.

It does not start programs: `common.groups` does, and finds them too.
"""

import io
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


def use_utf8_console() -> None:
    """Write UTF-8 on Windows, whose code page lacks characters that a title or a path may have."""
    if not IS_WINDOWS:
        return
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def is_open_to_others(mode: int) -> bool:
    """Tell whether the mode of a file lets other users read it.

    LIMIT: always False on Windows, where the mode says nothing: there only the folder that `init` makes keeps a secret
    private; lift by reading the access list of the file.
    """
    return not IS_WINDOWS and bool(mode & 0o077)

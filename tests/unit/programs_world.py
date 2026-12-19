"""Programs the tests of the checks start, stop and look for, on POSIX and on Windows."""

import os
import signal
import subprocess
import sys
import time
from typing import Any

EXISTS = [sys.executable, "-c", "import os; raise SystemExit(not os.path.isfile('b.txt'))"]
"""Passes when the folder has `b.txt`."""
NOTHING = [sys.executable, "-c", "pass"]
FAILS = [sys.executable, "-c", "raise SystemExit(1)"]
NOT_UTF8 = b"caf\xe9".decode(errors="surrogateescape")
"""As Python reads a name that is not UTF-8."""
NAMES_ARE_TEXT = "Windows keeps names as text, so no name there is outside UTF-8"
_WAIT_S = 10

if sys.platform == "win32":
    import ctypes

    STOPPABLE: dict[str, Any] = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    """Options that let `ask_to_stop` reach the program and not the test."""
    _ASK = signal.CTRL_BREAK_EVENT
    _SYNCHRONIZE = 0x100000
    _STILL_WAITING = 0x102

    def is_running(number: int) -> bool:
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(kernel.OpenProcess(_SYNCHRONIZE, False, number))
        if not handle:
            return False
        try:
            return bool(kernel.WaitForSingleObject(handle, 0) == _STILL_WAITING)
        finally:
            kernel.CloseHandle(handle)

else:
    STOPPABLE = {}
    """Options that let `ask_to_stop` reach the program and not the test."""
    _ASK = signal.SIGTERM

    def is_running(number: int) -> bool:
        try:
            os.kill(number, 0)
        except ProcessLookupError:
            return False
        return True


def possible(*names: str) -> list[str]:
    """Return the names this system can give a file. Windows refuses some characters and control codes."""
    if sys.platform != "win32":
        return list(names)
    return [
        name
        for name in names
        if not any(c in '<>:"\\|?*' or c < " " or "\udc80" <= c <= "\udcff" for c in name)
    ]


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def ask_to_stop(process: "subprocess.Popen[Any]") -> None:
    """Ask as a service manager does, or on Windows as Ctrl+Break does."""
    process.send_signal(_ASK)


def ends_soon(number: int) -> bool:
    """Tell whether a process is gone; the system may take a moment to forget a dead one."""
    deadline = time.monotonic() + _WAIT_S
    while is_running(number):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True

"""What every check needs to run an outside program: its words, its variables, a wait that can be stopped, an end.

Decides nothing about limits: each check has its own and says what passing one means.
"""

import shlex
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from typing import Any

from astronous.common.groups import Group

_WAIT_TURN_S = 0.2
_KILL_WAIT_S = 5
# Without these, programs for Windows do not find its libraries, its shell or a folder for temporary files.
_WINDOWS_VARIABLES = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP")

if sys.platform == "win32":
    STOP_SIGNALS = (signal.SIGTERM, signal.SIGBREAK)
    """Signals that ask this process to stop. Windows delivers only the second one, from Ctrl+Break."""
    _ESCAPE = ""
else:
    STOP_SIGNALS = (signal.SIGTERM,)
    """Signals that ask this process to stop."""
    _ESCAPE = "\\"


def split_command(text: str) -> list[str]:
    """Split a command into its arguments as a shell does. On Windows a backslash belongs to a path.

    Raises:
        ValueError: A quote is not closed.
    """
    words = shlex.shlex(text, posix=True, punctuation_chars=False)
    words.whitespace_split, words.commenters, words.escape = True, "", _ESCAPE
    return list(words)


def visible_variables(names: Iterable[str], environ: Mapping[str, str]) -> dict[str, str]:
    """Return the named variables that exist, with those Windows needs. `HOME` also brings its name on Windows."""
    asked = [*names, *_WINDOWS_VARIABLES]
    if "HOME" in asked:
        asked.append("USERPROFILE")
    return {name: environ[name] for name in asked if name in environ}


def run_captured(
    argv: Sequence[str], timeout_s: float, given: bytes = b"", **options: Any
) -> subprocess.CompletedProcess[bytes]:
    """Run a program to its end and keep all it printed.

    Unlike `subprocess.run`, it also ends the children of a late program: the `git` of Windows is one that only starts
    the real one, and that one would hold the pipes, and the caller, for as long as it runs.

    Raises:
        OSError: The program could not be started.
        subprocess.TimeoutExpired: It ran longer than `timeout_s`.
    """
    with tempfile.TemporaryFile() as source:
        source.write(given)
        source.seek(0)
        with Group(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options) as process:
            try:
                output, errors = process.communicate(timeout=timeout_s)
            except BaseException:
                end_group(process)
                raise
    return subprocess.CompletedProcess(list(argv), process.returncode, output, errors)


def wait_for(process: Group, timeout_s: float) -> int | None:
    """Return the exit code, or None when the program still runs after `timeout_s`.

    Waits in short turns, because Windows handles no signal during a wait.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        left = deadline - time.monotonic()
        with suppress(subprocess.TimeoutExpired):
            return process.wait(max(0, min(left, _WAIT_TURN_S)))
        if left <= 0:
            return None


def end_group(process: Group, grace_s: float = 0) -> None:
    """End the program and everything it started; nothing happens when all of it ended.

    Args:
        grace_s: How long a program that still runs may take to end by itself after it is asked to.
    """
    if grace_s and process.poll() is None:
        process.ask_to_end()
        wait_for(process, grace_s)
    process.kill()
    # A program stuck inside the system survives even this for a while, and must not hold the caller with it.
    wait_for(process, _KILL_WAIT_S)

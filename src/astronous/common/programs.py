"""Runs an outside program to its end, or ends it with everything it started when its time is over.

Decides nothing about limits: whoever calls has its own and says what passing one means.
"""

import subprocess
import tempfile
import time
from collections.abc import Sequence
from contextlib import suppress
from typing import Any

from astronous.common.groups import Group

_WAIT_TURN_S = 0.2
_KILL_WAIT_S = 5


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


def run_text(
    argv: Sequence[str], timeout_s: float, given: str = "", errors: str = "replace", **options: Any
) -> subprocess.CompletedProcess[str]:
    """Do the same with text: UTF-8 whatever the language of the system, and `\\n` at the end of each line.

    Args:
        errors: What to do with bytes that are not UTF-8, in the words of `bytes.decode`.
    """
    done = run_captured(argv, timeout_s, given.encode("utf-8", errors), **options)
    output, problems = (
        stream.decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")
        for stream in (done.stdout, done.stderr)
    )
    return subprocess.CompletedProcess(done.args, done.returncode, output, problems)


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
    process.end_now()
    # A program stuck inside the system survives even this for a while, and must not hold the caller with it.
    wait_for(process, _KILL_WAIT_S)

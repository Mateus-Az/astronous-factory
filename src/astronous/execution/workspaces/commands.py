"""Runs one prepare command with a time limit and a bounded memory of its output. Does not decide which."""

import contextlib
import os
import selectors
import signal
import subprocess
import time
from typing import IO

from astronous.execution.workspaces.model import Command, Ended, PrepareError

_KEPT_BYTES = 16_000
_POLL_S = 0.1


def run_command(command: Command) -> Ended:
    """Run a command in its own process group; nothing it started in that group survives it.

    Raises:
        PrepareError: It cannot start, or took longer than its limit.
    """
    name = " ".join(command.arguments)
    try:
        process = subprocess.Popen(
            command.arguments,
            cwd=command.folder,
            env=dict(command.environment),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as error:
        raise PrepareError(f"{name} cannot start: {error}") from error
    assert process.stdout is not None
    with process.stdout as stream:
        try:
            output, in_time = _follow(process, stream, time.monotonic() + command.timeout_s)
        finally:
            _end_group(process)
    if not in_time:
        raise PrepareError(f"{name} took longer than {command.timeout_s:g} s: {output[-400:]}")
    return Ended(process.returncode, output)


def _follow(process: "subprocess.Popen[bytes]", stream: IO[bytes], deadline: float) -> tuple[str, bool]:
    """Read until the process ends, even when a background child keeps the output open."""
    kept, ended = b"", False
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while time.monotonic() < deadline:
            ended = process.poll() is not None
            if selector.select(0 if ended else _POLL_S):
                block = os.read(stream.fileno(), 65536)
                kept = (kept + block)[-_KEPT_BYTES:]
                if block:
                    continue
                if not ended:
                    time.sleep(_POLL_S / 10)
            if ended:
                break
    return kept.decode("utf-8", "replace").strip(), ended


def _end_group(process: "subprocess.Popen[bytes]") -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()

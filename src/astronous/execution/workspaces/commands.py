"""Runs one prepare command with a time limit and a bounded memory of its output. Does not decide which."""

import contextlib
import os
import selectors
import subprocess
import threading
import time
from typing import IO

from astronous.common.groups import Group
from astronous.execution.system import PIPES_CAN_BE_SELECTED
from astronous.execution.workspaces.model import Command, Ended, PrepareError

_KEPT_BYTES = 16_000
_POLL_S = 0.1
_LAST_OUTPUT_S = 5.0
"""How long the output may still arrive after the whole group ended."""


def run_command(command: Command) -> Ended:
    """Run a command in a group of its own; nothing it started in that group survives it.

    Raises:
        PrepareError: It cannot start, or took longer than its limit.
    """
    name = " ".join(command.arguments)
    try:
        process = Group(
            command.arguments,
            cwd=command.folder,
            env=dict(command.environment),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except OSError as error:
        raise PrepareError(f"{name} cannot start: {error}") from error
    assert process.stdout is not None
    with process.stdout as stream:
        try:
            output, in_time = _follow(process, stream, time.monotonic() + command.timeout_s)
        finally:
            process.end_now()
            process.wait()
    if not in_time:
        raise PrepareError(f"{name} took longer than {command.timeout_s:g} s: {output[-400:]}")
    return Ended(process.returncode, output)


def _follow_by_selector(process: Group, stream: IO[bytes], deadline: float) -> tuple[str, bool]:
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


def _follow_by_thread(process: Group, stream: IO[bytes], deadline: float) -> tuple[str, bool]:
    """Read in a thread until the process ends; ending its group then closes the output a background child held."""
    kept = [b""]

    def read() -> None:
        while block := os.read(stream.fileno(), 65536):
            kept[0] = (kept[0] + block)[-_KEPT_BYTES:]

    reader = threading.Thread(target=read, name="prepare-output", daemon=True)
    reader.start()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(max(0.0, deadline - time.monotonic()))
    ended = process.poll() is not None
    process.end_now()
    reader.join(_LAST_OUTPUT_S)
    return kept[0].decode("utf-8", "replace").strip(), ended


_follow = _follow_by_selector if PIPES_CAN_BE_SELECTED else _follow_by_thread

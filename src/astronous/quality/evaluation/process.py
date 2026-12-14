"""Runs one outside program with a limit on its time and its output, and leaves no child behind.

Programs get an argument list, never a shell string, and their input from a file so a full pipe cannot block.
"""

import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from astronous.common.errors import AdapterError

MAX_OUTPUT_BYTES = 16 * 1024 * 1024
READ_BYTES = 1024 * 1024
_GRACE_S = 2.0


class Stopped(Exception):  # noqa: N818  (a request to stop is not a failure)
    """The campaign was interrupted while a program was running."""


@dataclass(frozen=True)
class Program:
    argv: Sequence[str]
    folder: Path
    environment: Mapping[str, str]
    timeout_s: float
    input: str = ""
    stop: threading.Event = field(default_factory=threading.Event)


@dataclass(frozen=True)
class Finished:
    """`returncode` is None when the program passed a limit and was killed; `limit` says which."""

    returncode: int | None
    output: str
    error_output: str
    limit: str = ""


def run(program: Program) -> Finished:
    """Run to the end, or to the first limit.

    Raises:
        AdapterError: The program could not be started.
        Stopped: `stop` was set meanwhile.
    """
    with tempfile.TemporaryFile() as given, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        given.write(program.input.encode("utf-8", "replace"))
        given.seek(0)
        try:
            process = subprocess.Popen(
                list(program.argv),
                cwd=program.folder,
                env=dict(program.environment),
                stdin=given,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
        except (OSError, ValueError) as error:
            raise AdapterError(f"cannot start {program.argv[0]!r}: {error}; check the command") from error
        try:
            limit = _wait(process, program, (out, err))
        finally:
            _end_group(process)
        return Finished(None if limit else process.returncode, _tail(out), _tail(err), limit)


def _wait(process: subprocess.Popen[bytes], program: Program, outputs: Sequence[IO[bytes]]) -> str:
    deadline = time.monotonic() + program.timeout_s
    pause = 0.01
    while True:
        with suppress(subprocess.TimeoutExpired):
            process.wait(pause)
            return ""
        if program.stop.is_set():
            raise Stopped
        if time.monotonic() >= deadline:
            return f"took longer than {program.timeout_s:g} s"
        if sum(os.fstat(output.fileno()).st_size for output in outputs) > MAX_OUTPUT_BYTES:
            return f"wrote more than {MAX_OUTPUT_BYTES} bytes"
        pause = min(pause * 2, 0.2)


def _end_group(process: subprocess.Popen[bytes]) -> None:
    """Stop everything the program started, politely only while the program itself still runs."""
    if process.poll() is None:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        with suppress(subprocess.TimeoutExpired):
            process.wait(_GRACE_S)
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _tail(stream: IO[bytes]) -> str:
    size = os.fstat(stream.fileno()).st_size
    stream.seek(max(0, size - READ_BYTES))
    return stream.read(READ_BYTES).decode("utf-8", "replace")

"""Runs a command and collects what it prints. It does not shorten anything."""

import os
import signal
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from types import FrameType

EXIT_NOT_FOUND = 127
EXIT_NOT_EXECUTABLE = 126
_FORWARDED = (signal.SIGTERM, signal.SIGINT)


@dataclass(frozen=True)
class Completed:
    output: bytes
    exit_code: int


def run_command(argv: Sequence[str]) -> Completed:
    """Run `argv` in a session of its own and return stdout and stderr together, with the exit code of the command.

    SIGTERM and SIGINT sent to this process go to the whole group of the command, so stopping the caller leaves no
    orphan behind; the exit code is then 128 plus the signal. A command that cannot start exits 127 (not found) or
    126 (not executable, or in a format the system cannot run) with a message as its output.
    """
    try:
        process = subprocess.Popen(
            list(argv), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True
        )
    except FileNotFoundError:
        return Completed(f"output_digest: command not found: {argv[0]}\n".encode(), EXIT_NOT_FOUND)
    except PermissionError:
        return Completed(f"output_digest: permission denied: {argv[0]}\n".encode(), EXIT_NOT_EXECUTABLE)
    except OSError as error:
        message = f"output_digest: cannot execute {argv[0]}: {error.strerror or error}\n"
        return Completed(message.encode(), EXIT_NOT_EXECUTABLE)
    with _forwarding(process) as received:
        output, _ = process.communicate()
    return Completed(output, _exit_code(process.returncode, received))


def _exit_code(returncode: int, received: list[int]) -> int:
    if received:
        return 128 + received[0]
    return returncode if returncode >= 0 else 128 - returncode


@contextmanager
def _forwarding(process: subprocess.Popen[bytes]) -> Iterator[list[int]]:
    received: list[int] = []

    def forward(number: int, _frame: FrameType | None) -> None:
        received.append(number)
        with suppress(ProcessLookupError):
            os.killpg(process.pid, number)

    previous = {}
    try:
        for number in _FORWARDED:
            previous[number] = signal.signal(number, forward)
    except ValueError:
        pass  # LIMIT: signals can only be handled in the main thread; elsewhere the command is not stopped with the caller.
    try:
        yield received
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)

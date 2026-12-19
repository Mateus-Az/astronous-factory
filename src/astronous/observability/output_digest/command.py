"""Runs a command and collects what it prints. It does not shorten anything."""

import signal
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from types import FrameType

from astronous.common.groups import Group

EXIT_NOT_FOUND = 127
EXIT_NOT_EXECUTABLE = 126
_FORWARDED = (signal.SIGTERM, signal.SIGINT)
_SIGNAL_CHECK_S = 0.5


@dataclass(frozen=True)
class Completed:
    output: bytes
    exit_code: int


def run_command(argv: Sequence[str]) -> Completed:
    """Run `argv` in a session of its own and return stdout and stderr together, with the exit code of the command.

    SIGTERM and SIGINT sent to this process go to the whole group of the command, so stopping the caller leaves no
    orphan behind; the exit code is then 128 plus the signal. Windows cannot pass them on, so there they end the group.
    A command that cannot start exits 127 (not found) or 126 (not executable, or in a format the system cannot run)
    with a message as its output.
    """
    try:
        process = Group(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except FileNotFoundError:
        return Completed(f"output_digest: command not found: {argv[0]}\n".encode(), EXIT_NOT_FOUND)
    except PermissionError:
        return Completed(f"output_digest: permission denied: {argv[0]}\n".encode(), EXIT_NOT_EXECUTABLE)
    except OSError as error:
        message = f"output_digest: cannot execute {argv[0]}: {error.strerror or error}\n"
        return Completed(message.encode(), EXIT_NOT_EXECUTABLE)
    with _forwarding(process) as received:
        output = _wait_for_output(process)
    return Completed(output, _exit_code(process.returncode, received))


def _wait_for_output(process: Group) -> bytes:
    # Windows runs no signal handler while the main thread waits without a limit.
    while True:
        with suppress(subprocess.TimeoutExpired):
            return process.communicate(timeout=_SIGNAL_CHECK_S)[0]


def _exit_code(returncode: int, received: list[int]) -> int:
    if received:
        return 128 + received[0]
    return returncode if returncode >= 0 else 128 - returncode


@contextmanager
def _forwarding(process: Group) -> Iterator[list[int]]:
    received: list[int] = []

    def forward(number: int, _frame: FrameType | None) -> None:
        received.append(number)
        process.pass_on(number)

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

"""Runs a program with a deadline and a cap on what it may print. It interprets nothing."""

import os
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass

from astronous.common.errors import AdapterError

MAX_INPUT_BYTES = 32 * 1024
_CHUNK = 65536


@dataclass(frozen=True)
class Outcome:
    exit_code: int
    output: bytes
    timed_out: bool
    too_long: bool

    @property
    def clean(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.too_long


def run_bounded(
    argv: Sequence[str],
    stdin: bytes = b"",
    timeout_s: float = 30.0,
    max_output_bytes: int = 1_000_000,
    environ: Mapping[str, str] | None = None,
) -> Outcome:
    """Run `argv` without a shell, in its own process group, and stop it when it is late or prints too much.

    Raises:
        AdapterError: The program cannot be started, or `stdin` is larger than `MAX_INPUT_BYTES`.
    """
    if len(stdin) > MAX_INPUT_BYTES:
        raise AdapterError(f"input of {len(stdin)} bytes is above the limit of {MAX_INPUT_BYTES}")
    process = _start(argv, environ)
    _feed(process, stdin)
    try:
        output, timed_out, too_long = _collect(process, timeout_s, max_output_bytes)
        if timed_out or too_long:
            _stop(process)
        code = process.wait()
    except BaseException:
        _stop(process)
        process.wait()
        raise
    finally:
        assert process.stdout is not None
        process.stdout.close()
    return Outcome(code if code >= 0 else 128 - code, bytes(output), timed_out, too_long)


def _start(argv: Sequence[str], environ: Mapping[str, str] | None) -> subprocess.Popen[bytes]:
    try:
        return subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=None if environ is None else dict(environ),
        )
    except OSError as error:
        raise AdapterError(
            f"cannot start {argv[0] if argv else 'an empty command'}: {error.strerror or error}"
        ) from error


def _feed(process: subprocess.Popen[bytes], data: bytes) -> None:
    assert process.stdin is not None
    with suppress(BrokenPipeError, OSError):
        process.stdin.write(data)
        process.stdin.close()


def _collect(process: subprocess.Popen[bytes], timeout_s: float, limit: int) -> tuple[bytearray, bool, bool]:
    assert process.stdout is not None
    deadline = time.monotonic() + timeout_s
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return output, True, False
            if not selector.select(remaining):
                continue
            chunk = os.read(process.stdout.fileno(), _CHUNK)
            if not chunk:
                return output, False, False
            output.extend(chunk)
            if len(output) > limit:
                return output[:limit], False, True


def _stop(process: subprocess.Popen[bytes]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)

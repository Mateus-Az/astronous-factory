"""Runs a program with a deadline and a cap on what it may print. It interprets nothing."""

import os
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import IO

from astronous.common.errors import AdapterError
from astronous.common.groups import Group

MAX_INPUT_BYTES = 32 * 1024
_CHUNK = 65536
_LAST_READ_S = 1.0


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
    assert process.stdin is not None and process.stdout is not None
    _in_background(_feed, process.stdin, stdin)
    output = bytearray()
    reader = _in_background(_read, process.stdout, output, max_output_bytes)
    try:
        reader.join(timeout_s)
        timed_out = reader.is_alive()
        too_long = not timed_out and len(output) > max_output_bytes
        printed = bytes(output[:max_output_bytes])
        if timed_out or too_long:
            process.end_now()
        code = process.wait()
    except BaseException:
        process.end_now()
        process.wait()
        raise
    finally:
        reader.join(_LAST_READ_S)
        # A child that left the group can keep the pipe open. Closed under the reader, its number could be given to
        # another file, and the reader would take the bytes of that one.
        if not reader.is_alive():
            process.stdout.close()
    return Outcome(code if code >= 0 else 128 - code, printed, timed_out, too_long)


def _start(argv: Sequence[str], environ: Mapping[str, str] | None) -> Group:
    try:
        return Group(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=None if environ is None else dict(environ),
        )
    except OSError as error:
        raise AdapterError(
            f"cannot start {argv[0] if argv else 'an empty command'}: {error.strerror or error}"
        ) from error


def _in_background(work: Callable[..., None], *arguments: object) -> threading.Thread:
    thread = threading.Thread(target=work, args=arguments, daemon=True)
    thread.start()
    return thread


def _feed(pipe: IO[bytes], data: bytes) -> None:
    # A program that ends without reading its input breaks the pipe, and the close then fails the same way.
    with suppress(OSError):
        pipe.write(data)
    with suppress(OSError):
        pipe.close()


def _read(pipe: IO[bytes], output: bytearray, limit: int) -> None:
    while len(output) <= limit and (chunk := os.read(pipe.fileno(), _CHUNK)):
        output.extend(chunk)

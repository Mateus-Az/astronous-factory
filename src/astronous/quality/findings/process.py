"""Runs one program with a limit on time and on kept output. Argument lists only, never a shell."""

import subprocess
import threading
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from astronous.common.groups import Group

_CHUNK = 65536
_KILL_WAIT_S = 2


@dataclass(frozen=True)
class Finished:
    """`code` is None when the program could not start or ran out of time; `output` then says which."""

    code: int | None
    output: str


@dataclass(frozen=True)
class Limits:
    timeout_s: float
    output_bytes: int


def run_program(
    argv: Sequence[str], folder: Path, environ: Mapping[str, str], limits: Limits, question: str | None = None
) -> Finished:
    """Run a program in its own process group and keep the end of its output.

    With `question`, the text goes to standard input and only standard output is kept.
    """
    try:
        process = Group(
            list(argv),
            cwd=folder,
            env=dict(environ),
            stdin=subprocess.DEVNULL if question is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if question is None else subprocess.DEVNULL,
        )
    except (OSError, ValueError) as error:
        return Finished(None, f"{argv[0]} could not start: {error}")
    # Unbuffered: a child that left the group may hold the pipe, and then a buffer would keep back what was printed
    # and hold up the close.
    process.stdout = process.stdout.detach()  # type: ignore[union-attr]
    try:
        output, in_time = _exchange(process, limits, (question or "").encode())
    finally:
        _kill_group(process)
    text = output.decode("utf-8", "replace")
    if not in_time:
        return Finished(None, f"stopped after {limits.timeout_s:g} s")
    return Finished(process.returncode, text)


def _exchange(process: Group, limits: Limits, pending: bytes) -> tuple[bytes, bool]:
    assert process.stdout is not None
    kept: list[bytes] = [b""]
    reader = threading.Thread(target=_drain, args=(process.stdout, kept, limits.output_bytes), daemon=True)
    reader.start()
    writer: threading.Thread | None = None
    if process.stdin is not None:
        writer = threading.Thread(target=_feed, args=(process.stdin, pending), daemon=True)
        writer.start()
    try:
        process.wait(limits.timeout_s)
        in_time = True
    except subprocess.TimeoutExpired:
        in_time = False
    finally:
        process.kill()
        with suppress(subprocess.TimeoutExpired):
            process.wait(_KILL_WAIT_S)
        reader.join(timeout=1.0)
        if writer is not None:
            writer.join(timeout=1.0)
    return kept[0], in_time


def _drain(stream: IO[bytes], kept: list[bytes], limit: int) -> None:
    try:
        while chunk := stream.read(_CHUNK):
            kept[0] = (kept[0] + chunk)[-limit:]
    except OSError:
        pass


def _feed(stream: IO[bytes], data: bytes) -> None:
    try:
        if data:
            stream.write(data)
    except OSError:
        pass
    finally:
        with suppress(OSError):
            stream.close()


def _kill_group(process: Group) -> None:
    process.kill()
    with suppress(subprocess.TimeoutExpired):
        process.wait(_KILL_WAIT_S)
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            with suppress(OSError):
                stream.close()

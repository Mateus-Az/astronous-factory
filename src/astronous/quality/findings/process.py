"""Runs one program with a limit on time and on kept output. Argument lists only, never a shell."""

import os
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

_CHUNK = 65536
_POLL_S = 0.05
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
        process = subprocess.Popen(
            list(argv),
            cwd=folder,
            env=dict(environ),
            stdin=subprocess.DEVNULL if question is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if question is None else subprocess.DEVNULL,
            start_new_session=True,
        )
    except (OSError, ValueError) as error:
        return Finished(None, f"{argv[0]} could not start: {error}")
    try:
        output, in_time = _Exchange(process, limits, (question or "").encode()).run()
    finally:
        _kill_group(process)
    text = output.decode("utf-8", "replace")
    if not in_time:
        return Finished(None, f"stopped after {limits.timeout_s:g} s")
    return Finished(process.returncode, text)


class _Exchange:
    """Feeds and reads a process at the same time, so a full pipe on either side cannot block the other."""

    def __init__(self, process: subprocess.Popen[bytes], limits: Limits, pending: bytes) -> None:
        self._process = process
        self._limits = limits
        self._pending = memoryview(pending)
        self._kept = b""
        self._open = True

    def run(self) -> tuple[bytes, bool]:
        """Return the kept output, and whether the program ended in time."""
        deadline = time.monotonic() + self._limits.timeout_s
        with selectors.DefaultSelector() as selector:
            self._register(selector)
            while self._open or self._process.poll() is None:
                if time.monotonic() >= deadline:
                    return self._kept, False
                ready = selector.select(_POLL_S)
                for key, _ in ready:
                    self._serve(selector, key)
                # A child left in the background may hold the pipe open after the program has ended.
                if not ready and self._process.poll() is not None:
                    break
        self._process.wait()
        return self._kept, True

    def _register(self, selector: selectors.BaseSelector) -> None:
        assert self._process.stdout is not None
        os.set_blocking(self._process.stdout.fileno(), False)
        selector.register(self._process.stdout, selectors.EVENT_READ, self._read)
        if self._process.stdin is not None:
            os.set_blocking(self._process.stdin.fileno(), False)
            selector.register(self._process.stdin, selectors.EVENT_WRITE, self._write)

    def _serve(self, selector: selectors.BaseSelector, key: selectors.SelectorKey) -> None:
        if not key.data(key.fd):
            selector.unregister(key.fileobj)
            if key.fileobj is self._process.stdout:
                self._open = False
            elif self._process.stdin is not None:
                self._process.stdin.close()

    def _read(self, descriptor: int) -> bool:
        data = os.read(descriptor, _CHUNK)
        self._kept = (self._kept + data)[-self._limits.output_bytes :]
        return bool(data)

    def _write(self, descriptor: int) -> bool:
        try:
            sent = os.write(descriptor, self._pending[:_CHUNK])
        except BrokenPipeError:  # The program may answer without reading all of the question.
            return False
        self._pending = self._pending[sent:]
        return bool(self._pending)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    with suppress(subprocess.TimeoutExpired):
        process.wait(_KILL_WAIT_S)
    for stream in (process.stdin, process.stdout):
        if stream is not None:
            with suppress(OSError):
                stream.close()

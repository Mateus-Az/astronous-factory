"""Runs one command with a time limit and an output limit, in its own process group, without a shell."""

import contextlib
import os
import selectors
import signal
import subprocess
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

Outcome = Literal["passed", "failed", "timeout", "missing", "too-much-output"]
TAIL_BYTES = 4000
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
KILL_WAIT_SECONDS = 5.0


@dataclass(frozen=True)
class RunResult:
    outcome: Outcome
    exit_code: int | None
    seconds: float
    tail: str


class Runner(Protocol):
    def run(self, argv: tuple[str, ...], cwd: Path, timeout: float, env: Mapping[str, str]) -> RunResult: ...


class ProcessRunner:
    """The real runner. Output is read as it comes and only the end is kept, so a noisy command costs a few kilobytes."""

    def run(self, argv: tuple[str, ...], cwd: Path, timeout: float, env: Mapping[str, str]) -> RunResult:
        started = time.monotonic()
        try:
            process = subprocess.Popen(  # noqa: S603 - argument list, never a shell
                argv,
                cwd=cwd,
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as error:
            return RunResult("missing", None, 0.0, str(error))
        outcome, tail = _watch(process, started + timeout)
        code = process.returncode
        if outcome is None:
            outcome = "passed" if code == 0 else "failed"
        return RunResult(outcome, code, time.monotonic() - started, tail)


def _watch(process: "subprocess.Popen[bytes]", deadline: float) -> tuple[Outcome | None, str]:
    assert process.stdout is not None
    tail: deque[bytes] = deque()
    kept = total = 0
    outcome: Outcome | None = None
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                outcome = "timeout"
                break
            if not selector.select(min(remaining, 0.5)):
                continue
            chunk = os.read(process.stdout.fileno(), 65536)
            if not chunk:
                break
            total += len(chunk)
            tail.append(chunk)
            kept += len(chunk)
            while kept - len(tail[0]) >= TAIL_BYTES:
                kept -= len(tail.popleft())
            if total > MAX_OUTPUT_BYTES:
                outcome = "too-much-output"
                break
    _finish(process, outcome is not None)
    return outcome, b"".join(tail)[-TAIL_BYTES:].decode("utf-8", errors="replace")


def _finish(process: "subprocess.Popen[bytes]", kill: bool) -> None:
    if kill:
        _signal_group(process, signal.SIGKILL)
    try:
        process.wait(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        _signal_group(process, signal.SIGKILL)
        process.wait()
    assert process.stdout is not None
    process.stdout.close()


def _signal_group(process: "subprocess.Popen[bytes]", number: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, number)

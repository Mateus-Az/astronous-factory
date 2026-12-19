"""Runs one command with a time limit and an output limit, in its own process group, without a shell."""

import os
import subprocess
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from astronous.common.groups import Group
from astronous.interface.onboarding.platform import resolve_executable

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
        resolved = (resolve_executable(argv[0], cwd, env), *argv[1:])
        try:
            process = Group(
                resolved,
                cwd=cwd,
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except OSError as error:
            return RunResult("missing", None, 0.0, str(error))
        outcome, tail = _watch(process, started + timeout)
        code = process.returncode
        if outcome is None:
            outcome = "passed" if code == 0 else "failed"
        return RunResult(outcome, code, time.monotonic() - started, tail)


def _watch(process: Group, deadline: float) -> tuple[Outcome | None, str]:
    assert process.stdout is not None
    tail: deque[bytes] = deque()
    done = threading.Event()
    overflow = threading.Event()

    def _drain() -> None:
        assert process.stdout is not None
        kept = total = 0
        try:
            while True:
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    break
                total += len(chunk)
                tail.append(chunk)
                kept += len(chunk)
                while kept - len(tail[0]) >= TAIL_BYTES:
                    kept -= len(tail.popleft())
                if total > MAX_OUTPUT_BYTES:
                    overflow.set()
                    break
        except OSError:
            pass
        finally:
            done.set()

    reader = threading.Thread(target=_drain, daemon=True)
    reader.start()
    finished = done.wait(timeout=max(0.0, deadline - time.monotonic()))
    outcome: Outcome | None = "too-much-output" if overflow.is_set() else (None if finished else "timeout")
    _finish(process, outcome is not None)
    reader.join(timeout=KILL_WAIT_SECONDS)
    return outcome, b"".join(tail)[-TAIL_BYTES:].decode("utf-8", errors="replace")


def _finish(process: Group, kill: bool) -> None:
    if kill:
        process.end_now()
    try:
        process.wait(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        process.end_now()
        process.wait()
    # What a build leaves behind, such as a compiler that waits for the next one, would hold the copy open.
    process.end_now()
    assert process.stdout is not None
    process.stdout.close()

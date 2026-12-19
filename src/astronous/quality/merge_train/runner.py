"""Runs the project's build and tests for one commit through a configured command. Knows no build system."""

import json
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import IO, Any

from astronous.common.groups import Group
from astronous.quality.merge_train.environment import child_environment
from astronous.quality.merge_train.errors import InfrastructureError
from astronous.quality.programs import end_group, wait_for

_TAIL_BYTES = 1 << 20


class Scope(StrEnum):
    FULL = "full"
    """Build and run whatever the project selects for the changes from `base` to `commit`."""
    BUILD = "build"
    TESTS = "tests"
    """Build and run only `tests`."""


class Status(StrEnum):
    PASSED = "passed"
    BUILD_FAILED = "build_failed"
    TESTS_FAILED = "tests_failed"
    INFRASTRUCTURE_ERROR = "infrastructure_error"


@dataclass(frozen=True)
class RunRequest:
    batch: int
    lane: int
    """Lets the command pick one machine per lane."""
    worktree: str
    base: str
    commit: str
    scope: Scope
    tests: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunResult:
    status: Status
    failures: tuple[str, ...] = ()
    error_files: tuple[str, ...] = ()
    detail: str = ""

    @property
    def passed(self) -> bool:
        return self.status is Status.PASSED


Runner = Callable[[RunRequest], RunResult]


def run_checked(runner: Runner, request: RunRequest, known_failures: Sequence[str]) -> RunResult:
    """Run and keep only failures that count: asked for, and not already red on the target.

    Raises:
        InfrastructureError: The machine failed, or the answer does not say what failed. Nobody is blamed.
    """
    result = runner(request)
    where = f"lane {request.lane}, commit {request.commit[:9]}"
    if result.status is Status.INFRASTRUCTURE_ERROR:
        raise InfrastructureError(f"{where}: {result.detail or 'the runner reported a machine failure'}")
    if result.status is not Status.TESTS_FAILED:
        return result
    if not result.failures:
        raise InfrastructureError(f"{where}: the runner reported failed tests without naming them")
    asked = set(request.tests) if request.scope is Scope.TESTS else set(result.failures)
    failures = tuple(sorted((set(result.failures) & asked) - set(known_failures)))
    return RunResult(Status.TESTS_FAILED if failures else Status.PASSED, failures, result.error_files)


class CommandRunner:
    """Feeds the request as JSON to a command and reads its answer from the last line it prints.

    Anything but a valid answer is a machine failure, never a failed test. Full output stays in `log_dir`.
    """

    def __init__(self, command: Sequence[str], timeout_s: float, log_dir: Path) -> None:
        self._command = list(command)
        self._timeout_s = timeout_s
        self._log_dir = log_dir

    def __call__(self, request: RunRequest) -> RunResult:
        log_dir = self._log_dir / f"batch-{request.batch}"
        log_dir.mkdir(parents=True, exist_ok=True)
        name = f"lane-{request.lane}-{request.commit[:9]}-{request.scope}-"
        with (
            tempfile.NamedTemporaryFile(
                "w+b", dir=log_dir, prefix=name, suffix=".out", delete=False
            ) as output,
            Path(output.name).with_suffix(".err").open("wb") as errors,
        ):
            code = self._execute(json.dumps(asdict(request)).encode(), output, errors)
            output.seek(max(0, output.seek(0, os.SEEK_END) - _TAIL_BYTES))
            tail = output.read().decode(errors="replace")
        if code is None:
            return _machine_failure(f"stopped after {self._timeout_s:g} s; output in {output.name}")
        return _parse_answer(tail) or _machine_failure(
            f"the runner exited with {code} without an answer; output in {output.name}"
        )

    def _execute(self, request: bytes, output: IO[bytes], errors: IO[bytes]) -> int | None:
        """Return the exit code, or None on a timeout."""
        # From a file: a runner that never reads a long request would hold a pipe, and the limit, on Windows.
        with tempfile.TemporaryFile() as given:
            given.write(request)
            given.seek(0)
            try:
                process = Group(
                    self._command, stdin=given, stdout=output, stderr=errors, env=child_environment()
                )
            except OSError as error:
                raise InfrastructureError(f"cannot start the runner {self._command[0]}: {error}") from error
            try:
                return wait_for(process, self._timeout_s)
            finally:
                if process.poll() is None:
                    end_group(process)


def _machine_failure(detail: str) -> RunResult:
    return RunResult(Status.INFRASTRUCTURE_ERROR, detail=detail)


def _parse_answer(output: str) -> RunResult | None:
    lines = output.strip().splitlines()
    try:
        answer: Mapping[str, Any] = json.loads(lines[-1])
        return RunResult(
            status=Status(answer["status"]),
            failures=_names(answer.get("failures")),
            error_files=_names(answer.get("error_files")),
            detail=str(answer.get("detail") or ""),
        )
    except (IndexError, KeyError, TypeError, ValueError, AttributeError):
        return None


def _names(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list | None):
        raise TypeError("expected a list of names")
    return tuple(str(item) for item in value or ())

"""Proves a proposal: runs its commands in a temporary copy of the project, and only with permission.

The original folder is never written. The copy leaves out Git data and the ignored folders, and the commands see a minimal
environment, so a login token of the person cannot reach them.
"""

import os
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.model import Command, Findings
from astronous.interface.onboarding.runner import Runner, RunResult

DEFAULT_TIMEOUT_SECONDS = 300.0
MAX_COPY_BYTES = 200 * 1024 * 1024
MAX_COPY_FILES = 20_000
SAFE_ENVIRONMENT = ("PATH", "LANG", "LC_ALL", "TZ")


@dataclass(frozen=True)
class Planned:
    where: str
    command: Command


@dataclass(frozen=True)
class Checked:
    planned: Planned
    result: RunResult


def plan(findings: Findings, overrides: Mapping[str, tuple[str, ...]] | None = None) -> tuple[Planned, ...]:
    """The commands a check would run, in order: for each component, configure, build, lint, test."""
    replaced = overrides or {}
    planned = [
        Planned(component.directory, command)
        for component in findings.components
        for command in component.commands
        if command.kind not in replaced
    ]
    planned.extend(
        Planned(".", Command(kind, argv, "your answer", 1.0)) for kind, argv in sorted(replaced.items())
    )
    return tuple(planned)


def copy_project(source: Path, target: Path, ignore_dirs: frozenset[str]) -> int:
    """Copy regular files without links or ignored folders. Refuses a project larger than the limits.

    Raises:
        OnboardingError: The project is too big to copy for a check.
    """
    count = size = 0
    for root, folders, names in os.walk(source, followlinks=False):
        folders[:] = sorted(
            name for name in folders if name not in ignore_dirs and not Path(root, name).is_symlink()
        )
        for name in sorted(names):
            path = Path(root, name)
            if path.is_symlink() or not path.is_file():
                continue
            count += 1
            size += path.stat().st_size
            if count > MAX_COPY_FILES or size > MAX_COPY_BYTES:
                raise OnboardingError(
                    f"{source} is larger than a check copies ({MAX_COPY_FILES} files or {MAX_COPY_BYTES // 2**20} MB); run the commands yourself"
                )
            destination = target / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
    return count


def run_checks(
    planned: Iterable[Planned],
    source: Path,
    ignore_dirs: frozenset[str],
    runner: Runner,
    environ: Mapping[str, str],
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    on_result: Callable[[Checked], None] = lambda checked: None,
) -> tuple[Checked, ...]:
    """Run each command in a temporary copy. The copy is removed even when a command hangs or the run is interrupted."""
    results: list[Checked] = []
    with tempfile.TemporaryDirectory(prefix="astronous-check-") as scratch:
        copy = Path(scratch, "project")
        copy.mkdir()
        copy_project(source, copy, ignore_dirs)
        env = _environment(environ, Path(scratch, "home"))
        for item in planned:
            checked = Checked(item, _run_one(item, copy, runner, env, timeout))
            results.append(checked)
            on_result(checked)
    return tuple(results)


def _environment(environ: Mapping[str, str], home: Path) -> dict[str, str]:
    home.mkdir(exist_ok=True)
    env = {name: environ[name] for name in SAFE_ENVIRONMENT if name in environ}
    env.update(HOME=str(home), CI="1")
    return env


def _run_one(item: Planned, copy: Path, runner: Runner, env: Mapping[str, str], timeout: float) -> RunResult:
    argv = item.command.argv
    if not _program_exists(argv[0], copy, env):
        return RunResult("missing", None, 0.0, f"{argv[0]} is not installed or not on PATH")
    return runner.run(argv, copy, timeout, env)


def _program_exists(program: str, copy: Path, env: Mapping[str, str]) -> bool:
    if "/" in program:
        path = copy / program
        return path.is_file() and os.access(path, os.X_OK)
    return shutil.which(program, path=env.get("PATH")) is not None

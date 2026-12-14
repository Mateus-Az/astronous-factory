"""Records a past request as a case: the project as it was, the request, and the tests that accepted the work.

The case is a plain copy, so it still runs when the repository has moved on. It reads the repository only.
"""

import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from astronous.common import files
from astronous.common.errors import ConfigError
from astronous.quality.evaluation.agents import environment
from astronous.quality.evaluation.cases import NAME
from astronous.quality.evaluation.checks import TOOL_VARIABLES
from astronous.quality.evaluation.trees import changed_paths, fingerprints, matches_any

_GIT_TIMEOUT_S = 300


@dataclass(frozen=True)
class PastRequest:
    repository: Path
    start: str
    """Commit the work started from."""
    accepted: str
    """Commit that people accepted."""
    request: str
    tests: tuple[str, ...]
    """Patterns of the files that hold tests; the agent never sees the accepted version of these."""
    check: tuple[str, ...]
    setup: tuple[tuple[str, ...], ...] = ()


def record(past: PastRequest, target: Path) -> None:
    """Write the case folder in one step.

    Raises:
        ConfigError: The target exists, a commit is unknown, or the accepted work changed no test.
    """
    if target.exists():
        raise ConfigError(f"{target} already exists; choose another folder")
    if not NAME.fullmatch(target.name):
        raise ConfigError(f"{target.name!r}: name the case with lowercase letters, digits, _ and -")
    if not past.request.strip():
        raise ConfigError("the request is empty")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{target.name}-", dir=target.parent) as name:
        draft = Path(name) / "case"
        _write(past, draft, Path(name) / "accepted")
        draft.rename(target)


def _write(past: PastRequest, draft: Path, accepted: Path) -> None:
    commits = {name: _commit(past.repository, name) for name in (past.start, past.accepted)}
    _export(past.repository, commits[past.start], draft / "project")
    _export(past.repository, commits[past.accepted], accepted)
    after = fingerprints(accepted)
    changed = changed_paths(fingerprints(draft / "project"), after)
    tests = [path for path in changed if path in after and matches_any(path, past.tests)]
    if not tests:
        raise ConfigError(
            f"the accepted work changed no file that matches {', '.join(past.tests)}; check --tests"
        )
    work = [path for path in changed if path not in tests]
    _copy(accepted, tests, draft / "checks")
    _copy(accepted, [path for path in work if path in after], draft / "solutions" / "accepted")
    _write_yaml(
        draft / "case.yaml",
        {
            "summary": past.request.strip().splitlines()[0][:100],
            "request": past.request,
            "setup": [list(command) for command in past.setup],
            "checks": [{"name": "accepted-tests", "command": list(past.check), "timeout": "10m"}],
            "origin": {"start": commits[past.start], "accepted": commits[past.accepted]},
        },
    )
    good = {
        "decision": "done",
        "folder": "solutions/accepted",
        "deleted": [p for p in work if p not in after],
    }
    _write_yaml(
        draft / "solutions.yaml", {"good": {"accepted": good}, "bad": {"unchanged": {"decision": "done"}}}
    )


def _copy(source: Path, names: Sequence[str], target: Path) -> None:
    target.mkdir(parents=True)
    for name in names:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source / name, target / name, follow_symlinks=False)


def _write_yaml(path: Path, value: dict[str, Any]) -> None:
    files.write_text(path, yaml.safe_dump(value, sort_keys=False, allow_unicode=True))


def _commit(repository: Path, name: str) -> str:
    return _git(
        repository, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}"
    ).strip()


def _export(repository: Path, commit: str, target: Path) -> None:
    """Write the files of a commit through a private index, so the repository of the user stays as it is."""
    target.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as folder:
        index = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
        _git(repository, "read-tree", commit, variables=index)
        _git(repository, "checkout-index", "--all", f"--prefix={target.resolve()}/", variables=index)


def _git(repository: Path, *arguments: str, variables: dict[str, str] | None = None) -> str:
    command = ["git", "-C", str(repository), *arguments]
    try:
        done = subprocess.run(
            command,
            env=environment(TOOL_VARIABLES) | (variables or {}),
            capture_output=True,
            encoding="utf-8",
            timeout=_GIT_TIMEOUT_S,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        reason = error.stderr.strip()[-300:] or "unknown commit or not a repository"
        raise ConfigError(f"git {arguments[0]} {arguments[-1]!r} failed in {repository}: {reason}") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConfigError(f"git {arguments[0]} failed in {repository}: {error}") from error
    return done.stdout

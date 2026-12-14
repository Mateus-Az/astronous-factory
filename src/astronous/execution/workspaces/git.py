"""Runs Git with hooks off and no way to ask a question. Knows nothing about the pool."""

import os
import subprocess
from pathlib import Path

from astronous.execution.workspaces.model import GitError

_TIMEOUT_S = 600
_NO_PROGRAMS = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


def git(repository: Path, *arguments: str, sent: str = "") -> str:
    """Run one command on a repository, or fail.

    Raises:
        GitError: It failed, did not start or took too long.
    """
    return _run(["-C", str(repository), *_NO_PROGRAMS, *arguments], sent)


def git_tree(tree: Path, *arguments: str) -> str:
    """Run one command on a checkout. Never climbs to a repository above it when its own is damaged."""
    place = ("-C", str(tree), f"--git-dir={tree / '.git'}", f"--work-tree={tree}")
    return _run([*place, *_NO_PROGRAMS, *arguments], "")


def _run(arguments: list[str], sent: str) -> str:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        result = subprocess.run(
            ["git", *arguments],
            input=sent,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=_TIMEOUT_S,
            env={**kept, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"},
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitError(f"git did not run: {error}") from error
    if result.returncode:
        raise GitError(f"git failed (exit {result.returncode}): {result.stderr.strip()[-400:]}")
    return result.stdout

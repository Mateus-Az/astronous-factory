"""Runs Git for the worker, with the hooks of every repository off and no way to ask a question."""

import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

from astronous.common.errors import AdapterError

_TIMEOUT_S = 900
# A repository an agent could write to must never make the worker run a program.
_SAFE = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "core.quotepath=off")


class GitError(AdapterError):
    """Git failed. The message has the end of what it said."""


def git(folder: Path, *arguments: str) -> str:
    """Run one command and return its output without the last line break.

    Raises:
        GitError: It failed, did not start or took too long.
    """
    result = attempt(folder, *arguments)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-400:]
        raise GitError(f"git {arguments[0]} failed (exit {result.returncode}): {detail}")
    return result.stdout.rstrip("\n")


def attempt(folder: Path, *arguments: str) -> "subprocess.CompletedProcess[str]":
    """Run one command whose failure may be an answer."""
    try:
        return subprocess.run(
            ["git", "-C", str(folder), *_SAFE, *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TIMEOUT_S,
            env=_environment(os.environ),
            start_new_session=True,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitError(f"git {arguments[0]} did not run: {error}") from error


def _environment(environ: Mapping[str, str]) -> dict[str, str]:
    kept = {name: value for name, value in environ.items() if not name.startswith("GIT_")}
    return {**kept, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}

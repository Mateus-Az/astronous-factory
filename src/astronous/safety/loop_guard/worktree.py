"""Fingerprints a git working copy so the guard can tell whether the agent changed anything."""

import hashlib
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from astronous.common.errors import AdapterError

GIT_TIMEOUT_SECONDS = 60


def _git(path: Path, *arguments: str) -> str | None:
    # A setting in the watched copy, which the agent writes, may name a program: never let git run one.
    command = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    command += ["-C", str(path), *arguments]
    # A variable such as GIT_DIR, set inside a hook, would answer about another repository.
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("GIT_") or name.startswith("GIT_CONFIG")
    }
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            env=environment,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AdapterError(f"could not run git in {path} ({error}); check that git is installed") from error
    return done.stdout if done.returncode == 0 else None


def _status_paths(status: str) -> list[str]:
    return [entry[3:] for entry in status.split("\0") if len(entry) > 3]


def _stamp(path: Path) -> str:
    try:
        info = path.stat()
    except OSError:
        return "missing"
    return f"{info.st_mtime_ns}:{info.st_size}"


def fingerprint(path: Path, watched_files: Sequence[str] = ()) -> str:
    """Return a value that changes when HEAD, the git status, any dirty file or any watched file changes.

    Raises:
        AdapterError: git cannot be run or answer, or `path` is not inside a git working copy.
    """
    top = _git(path, "rev-parse", "--show-toplevel")
    if not top:
        raise AdapterError(f"{path} is not a git working copy; pass `diff_signature` in the event instead")
    status = _git(path, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    if status is None:
        raise AdapterError(f"git could not read the status of {path}; run `git status` there to see why")
    # Git names changed files from the top of the repository, wherever the agent works in it.
    changed = [(relative, Path(top.rstrip("\n")) / relative) for relative in sorted(_status_paths(status))]
    watched = [(relative, path / relative) for relative in watched_files]
    digest = hashlib.sha256((_git(path, "rev-parse", "--verify", "-q", "HEAD") or "").encode())
    for relative, file in (*changed, *watched):
        digest.update(f"{relative}={_stamp(file)};".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()[:16]

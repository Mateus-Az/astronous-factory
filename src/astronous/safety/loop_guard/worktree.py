"""Fingerprints a git working copy so the guard can tell whether the agent changed anything."""

import hashlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

from astronous.common.errors import AdapterError

GIT_TIMEOUT_SECONDS = 60


def _git(path: Path, *arguments: str) -> str:
    command = ["git", "--no-optional-locks", "-C", str(path), *arguments]
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AdapterError(f"could not run git in {path} ({error}); check that git is installed") from error
    return done.stdout if done.returncode == 0 else ""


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
        AdapterError: git cannot be run, or `path` is not inside a git repository.
    """
    if not _git(path, "rev-parse", "--is-inside-work-tree").strip():
        raise AdapterError(f"{path} is not a git working copy; pass `diff_signature` in the event instead")
    digest = hashlib.sha256(_git(path, "rev-parse", "--verify", "-q", "HEAD").encode())
    for relative in sorted(
        _status_paths(_git(path, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"))
    ):
        digest.update(f"{relative}={_stamp(path / relative)};".encode())
    for relative in watched_files:
        digest.update(f"{relative}={_stamp(path / relative)};".encode())
    return digest.hexdigest()[:16]

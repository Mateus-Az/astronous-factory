"""Restore journal: the original bytes of the file being mutated, written before the first change.

A crash or `kill -9` skips every `finally`; the next run reads this file and puts the bytes back.
"""

import base64
import hashlib
from pathlib import Path

from astronous.common import files
from astronous.common.errors import StateError


def journal_path(state_dir: Path, worktree: Path) -> Path:
    """Return the journal file of one worktree; two worktrees never share one."""
    return state_dir / f"journal-{_worktree_key(worktree)}.json"


def lock_path(state_dir: Path, worktree: Path) -> Path:
    """Return the lock file that makes runs on one worktree take turns."""
    return state_dir / f"run-{_worktree_key(worktree)}.lock"


def _worktree_key(worktree: Path) -> str:
    return hashlib.sha1(str(worktree.resolve()).encode()).hexdigest()[:10]


def record(state_dir: Path, worktree: Path, relative_path: str, original: bytes) -> None:
    files.write_json(
        journal_path(state_dir, worktree),
        {
            "path": relative_path,
            "sha256": hashlib.sha256(original).hexdigest(),
            "bytes": base64.b64encode(original).decode("ascii"),
        },
    )


def clear(state_dir: Path, worktree: Path) -> None:
    journal_path(state_dir, worktree).unlink(missing_ok=True)


def recover(state_dir: Path, worktree: Path) -> int:
    """Put back the file a dead run left mutated. Return how many files were restored (0 or 1).

    Raises:
        StateError: The journal is damaged or points outside the worktree; nothing is written.
    """
    stored = files.read_json(journal_path(state_dir, worktree))
    if stored is None:
        return 0
    worktree = worktree.resolve()
    try:
        original = base64.b64decode(stored["bytes"])
        link = worktree / stored["path"]
        target = link.resolve()
        intact = hashlib.sha256(original).hexdigest() == stored["sha256"]
    except (KeyError, ValueError, TypeError) as error:
        raise StateError(f"{journal_path(state_dir, worktree)} is damaged; remove it") from error
    if not intact or worktree not in target.parents or link.is_symlink():
        raise StateError(f"{journal_path(state_dir, worktree)} does not match this worktree; remove it")
    if target.exists() and not target.is_file():
        raise StateError(f"{target} is not a regular file; move it aside before recovery")
    target.write_bytes(original)  # also when the file is gone: the journal may hold the last copy
    clear(state_dir, worktree)
    return 1

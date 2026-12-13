"""Questions to Git about a working copy, and the two commands that change one. Every question fails closed:
an answer Git could not give is "no", never "yes"."""

import subprocess
from collections.abc import Sequence
from pathlib import Path

from astronous.common.errors import AdapterError

_OPEN_OPERATIONS = (
    "MERGE_HEAD",
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "index.lock",
)


def _run(path: Path, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=False)


def _text(path: Path, *args: str) -> str | None:
    done = _run(path, args)
    return done.stdout.strip() if done.returncode == 0 else None


def git_dir(path: Path) -> Path | None:
    found = _text(path, "rev-parse", "--path-format=absolute", "--git-dir")
    return Path(found) if found else None


def open_operation(path: Path) -> str | None:
    """Return the name of the Git operation in progress, or None. An unreadable directory counts as busy."""
    directory = git_dir(path)
    if directory is None:
        return "unreadable git directory"
    return next((name for name in _OPEN_OPERATIONS if (directory / name).exists()), None)


def is_dirty(path: Path) -> bool:
    """True when anything is edited or untracked, or when Git cannot tell."""
    status = _text(path, "status", "--porcelain")
    return status is None or bool(status)


def unpublished_commits(path: Path, remote: str) -> int | None:
    """Count commits of HEAD that no ref of `remote` contains; None when Git cannot tell."""
    count = _text(path, "rev-list", "--count", "HEAD", "--not", f"--remotes={remote}")
    return int(count) if count and count.isdigit() else None


def proof_in_main(path: Path, ref: str, main_refs: Sequence[str]) -> str | None:
    """Return why `ref` is in main (as an ancestor, or commit by commit after a squash or a pick), or None."""
    for main in main_refs:
        if _text(path, "rev-parse", "-q", "--verify", main) is None:
            continue
        if _text(path, "rev-parse", "-q", "--verify", ref) is None:
            return None
        if _run(path, ["merge-base", "--is-ancestor", ref, main]).returncode == 0:
            return f"{ref} is an ancestor of {main}"
        picked = _text(path, "cherry", main, ref)
        if picked is not None and not any(line.startswith("+") for line in picked.splitlines()):
            return f"every commit of {ref} has an equivalent in {main}"
    return None


def prunable_count(repository: Path) -> int:
    """How many worktree records point at a directory that no longer exists."""
    done = _run(repository, ["worktree", "prune", "--dry-run", "-v"])
    # Git reports what it would remove on standard error.
    return done.stderr.count("Removing") if done.returncode == 0 else 0


def prune(repository: Path) -> None:
    done = _run(repository, ["worktree", "prune"])
    if done.returncode:
        raise AdapterError(f"git worktree prune failed in {repository}: {done.stderr.strip()}")


def remove_worktree(path: Path) -> None:
    """Remove a worktree without `--force`: Git itself refuses a dirty one.

    Raises:
        AdapterError: Git refused or could not find the repository.
    """
    common = _text(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common is None:
        raise AdapterError(f"{path} is not a Git working copy; nothing was removed")
    done = subprocess.run(
        ["git", "--git-dir", common, "worktree", "remove", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        raise AdapterError(f"git refused to remove {path}: {done.stderr.strip()}")

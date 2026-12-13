"""Turns a worktree into one commit, uncommitted edits included, without touching the worktree or its index."""

import os
from pathlib import Path

from astronous.quality.collision.git import Git
from astronous.quality.collision.model import UnreadableBranchError

_OPERATION_MARKS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
_IDENTITY = {
    "GIT_AUTHOR_NAME": "collision",
    "GIT_AUTHOR_EMAIL": "collision@example.com",
    "GIT_COMMITTER_NAME": "collision",
    "GIT_COMMITTER_EMAIL": "collision@example.com",
}


def require_settled(git: Git) -> None:
    """Refuse a worktree in the middle of a merge or rebase: its content is neither side.

    Raises:
        UnreadableBranchError: An operation is in progress.
    """
    git_dir = Path(git.run("rev-parse", "--absolute-git-dir").strip())
    for mark in _OPERATION_MARKS:
        if (git_dir / mark).exists():
            raise UnreadableBranchError(f"a Git operation is in progress ({mark}); finish or abort it")


def commit_worktree(git: Git, head: str, index_file: Path, max_file_bytes: int) -> str:
    """Return a commit with the edits on top of `head`, or `head` itself when there are none.

    The objects go where `git` writes them, never to the repository. A missing file is not a deletion: a sparse
    worktree lacks thousands of them.
    """
    paths = _edited_paths(git, head, max_file_bytes)
    if not paths:
        return head
    index = {"GIT_INDEX_FILE": str(index_file)}
    names = [os.fsencode(path) for path in paths]
    blobs = git.run("hash-object", "-w", "--stdin-paths", stdin=b"\n".join(names) + b"\n").split()
    entries = [
        f"{_mode(git.path / path)} {blob}\t".encode() + name
        for path, blob, name in zip(paths, blobs, names, strict=True)
    ]
    git.run("read-tree", head, variables=index)
    git.run("update-index", "-z", "--index-info", stdin=b"\0".join(entries) + b"\0", variables=index)
    tree = git.run("write-tree", variables=index).strip()
    index_file.unlink(missing_ok=True)
    return git.run("commit-tree", "-p", head, "-m", "snapshot", tree, variables=_IDENTITY).strip()


def _edited_paths(git: Git, head: str, max_file_bytes: int) -> list[str]:
    # Git also calls deleted a file reached through a linked directory; on disk it looks like a regular file.
    present = "--diff-filter=d"
    tracked = git.paths("diff", "--no-renames", "--no-ext-diff", "--name-only", present, "-z", head)
    untracked = git.paths("ls-files", "--others", "--exclude-standard", "-z")
    return sorted(
        path
        for path in tracked | untracked
        if _is_regular(git.path / path)
        and (path in tracked or (git.path / path).stat().st_size <= max_file_bytes)
        # LIMIT: uncommitted files with a line break in the name are skipped; `hash-object` reads one per line.
        and "\n" not in path
    )


def _is_regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _mode(path: Path) -> str:
    return "100755" if os.access(path, os.X_OK) else "100644"

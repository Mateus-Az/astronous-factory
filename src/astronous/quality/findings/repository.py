"""Reads a Git repository without changing it: what a commit changes, and its files in a separate folder."""

import os
import re
import subprocess
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path

from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.model import Change

_TIMEOUT_S = 100
_PLAIN_DIFF = (
    "--no-renames",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--submodule=short",
    "--inter-hunk-context=0",
)
"""Whatever the user's Git configuration says, the diff has one known shape."""

_HUNK = re.compile(rb"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def read_change(repository: Path, base: str, commit: str) -> Change:
    """Compare a commit with the point where it left `base`."""
    tip, target = _resolve(repository, commit), _resolve(repository, base)
    origin = _git(repository, "merge-base", target, tip).decode().strip()
    options = (*_PLAIN_DIFF, f"{origin}..{tip}", "--")
    paths = _changed_paths(_git(repository, "diff", "--name-status", "-z", *options))
    files: dict[str, tuple[tuple[int, int], ...]] = {}
    changed = 0
    # Git quotes unusual names inside a diff but not here, and both lists come in the same order.
    for path, hunks in zip(paths, _hunks(_git(repository, "diff", "-U0", *options)), strict=True):
        files[path] = files.get(path, ()) + tuple(_touched_lines(start, added) for start, added, _ in hunks)
        changed += sum(added + removed for _, added, removed in hunks)
    return Change(tip, origin, files, changed)


def export(repository: Path, commit: str, folder: Path) -> None:
    """Write the files of a commit into `folder`. The repository, its index and its worktrees stay as they are."""
    folder.mkdir(parents=True)
    # Naming both folders makes it work in a bare repository too, which is what a worker has.
    target, store = folder.resolve(), _git(repository, "rev-parse", "--absolute-git-dir").decode().strip()
    with tempfile.TemporaryDirectory() as private:
        environ = {
            "GIT_DIR": store,
            "GIT_WORK_TREE": str(target),
            "GIT_INDEX_FILE": str(Path(private) / "index"),
        }
        _git(target, "read-tree", commit, environ=environ)
        _git(target, "checkout-index", "--all", environ=environ)


def _changed_paths(listing: bytes) -> Iterator[str]:
    fields = listing.split(b"\0")[:-1]
    for status, name in zip(fields[::2], fields[1::2], strict=True):
        yield name.decode("utf-8", "replace")
        if status == b"T":  # A file that became a link has two sections in the diff: one removed, one added.
            yield name.decode("utf-8", "replace")


def _touched_lines(start: int, added: int) -> tuple[int, int]:
    """Return the added lines, or the two lines around the place where lines were only removed."""
    return (start, start + added - 1) if added else (start, start + 1)


def _hunks(diff: bytes) -> Iterator[list[tuple[int, int, int]]]:
    """Yield, for each file, its hunks as (first added line, lines added, lines removed)."""
    current: list[tuple[int, int, int]] | None = None
    for line in diff.split(b"\n"):
        if line.startswith(b"diff --git "):
            if current is not None:
                yield current
            current = []
        elif current is not None and (match := _HUNK.match(line)):
            removed, start, added = match.groups()
            current.append((int(start), int(added or 1), int(removed or 1)))
    if current is not None:
        yield current


def _resolve(repository: Path, reference: str) -> str:
    name = f"{reference}^{{commit}}"
    return _git(repository, "rev-parse", "--verify", "--quiet", "--end-of-options", name).decode().strip()


def _git(repository: Path, *arguments: str, environ: Mapping[str, str] | None = None) -> bytes:
    command = ["git", "-C", str(repository), "-c", "core.fsmonitor=false", *arguments]
    # Inherited GIT_* variables would point Git at another repository.
    clean = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            check=False,
            timeout=_TIMEOUT_S,
            env=clean | {"GIT_LFS_SKIP_SMUDGE": "1", "GIT_TERMINAL_PROMPT": "0"} | dict(environ or {}),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise FindingError(f"git {arguments[0]} did not finish: {error}") from error
    if done.returncode:
        detail = done.stderr.decode("utf-8", "replace").strip()[-200:] or f"cannot find {arguments[-1]}"
        raise FindingError(f"git {arguments[0]} failed in {repository}: {detail}")
    return done.stdout

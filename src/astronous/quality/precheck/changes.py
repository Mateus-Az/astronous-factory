"""What changed, as the rules see it: files, added lines, removed lines and file text.

A rule never calls git or opens a file. In full mode every line of every file counts as added, and only the
file being read is held in memory.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.quality.precheck.config import Limits
from astronous.quality.precheck.git import Git
from astronous.quality.precheck.globs import matches
from astronous.quality.precheck.model import Line

_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")
_NUL_PROBE_BYTES = 4096


@dataclass(frozen=True)
class Patch:
    added: Mapping[str, list[Line]]
    removed: Mapping[str, list[str]]


class _PatchReader:
    """Reads a zero-context unified diff one line at a time.

    Header lines (`---`, `+++`) count only before a file's first hunk, because a removed line that starts
    with `--` looks like one. A file whose changed text passes `max_bytes` is dropped.
    """

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self.added: dict[str, list[Line]] = {}
        self.removed: dict[str, list[str]] = {}
        self._sizes: dict[str, int] = {}
        self._in_header = False
        self._old_path = ""
        self._path = ""
        self._number = 0

    def feed(self, line: str) -> None:
        if line.startswith("diff --git "):
            self._in_header, self._old_path, self._path = True, "", ""
        elif line.startswith("@@"):
            self._in_header = False
            hunk = _HUNK.match(line)
            self._number = int(hunk[1]) if hunk else 0
        elif self._in_header:
            self._read_header(line)
        elif self._path and line.startswith(("+", "-")):
            self._read_change(line)

    def _read_header(self, line: str) -> None:
        if line.startswith("--- "):
            self._old_path = _header_path(line[4:], "a/")
        elif line.startswith("+++ "):
            self._path = _header_path(line[4:], "b/") or self._old_path

    def _read_change(self, line: str) -> None:
        size = self._sizes[self._path] = self._sizes.get(self._path, 0) + len(line)
        if size > self.max_bytes:
            self.added.pop(self._path, None)
            self.removed.pop(self._path, None)
        elif line.startswith("+"):
            self.added.setdefault(self._path, []).append((self._number, line[1:]))
            self._number += 1
        else:
            self.removed.setdefault(self._path, []).append(line[1:])


def parse_patch(lines: Iterable[str], max_bytes: int) -> Patch:
    """Collect added and removed lines per file from a `git diff -U0` stream."""
    reader = _PatchReader(max_bytes)
    for line in lines:
        reader.feed(line)
    return Patch(reader.added, reader.removed)


def _header_path(raw: str, prefix: str) -> str:
    cleaned = raw.split("\t")[0]
    return cleaned[len(prefix) :] if cleaned.startswith(prefix) else ""


def read_text(root: Path, path: str, limits: Limits) -> str | None:
    """Return a file's text, or `None` when it is missing, binary or over the size limit."""
    if path.lower().endswith(limits.binary_suffixes):
        return None
    file = root / path
    try:
        if not file.is_file() or file.stat().st_size > limits.max_file_bytes:
            return None
        data = file.read_bytes()
    except OSError:
        return None
    return None if b"\0" in data[:_NUL_PROBE_BYTES] else data.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class Changes:
    """The files that differ from the base (or the whole tree) and how to read them."""

    root: Path
    tree: tuple[str, ...]
    status: Mapping[str, str]
    patch: Patch | None
    limits: Limits

    @property
    def compares_to_base(self) -> bool:
        return self.patch is not None

    def read(self, path: str) -> str:
        """Return the text of a working-tree file; empty when missing, binary or over the size limit."""
        return read_text(self.root, path, self.limits) or ""

    def added_lines(self, path: str) -> list[Line]:
        if self.patch is not None:
            return self.patch.added.get(path, [])
        return list(enumerate(self.read(path).splitlines(), 1))

    def removed_lines(self, path: str) -> list[str]:
        return self.patch.removed.get(path, []) if self.patch is not None else []


def load_changes(git: Git, limits: Limits, merge_base: str | None) -> Changes:
    """Describe the change since `merge_base`, or the whole tree when it is `None`."""
    tree = tuple(path for path in git.tree_paths() if not matches(path, limits.ignored_globs))
    if merge_base is None:
        return Changes(git.root, tree, dict.fromkeys(tree, "M"), None, limits)
    patch = parse_patch(
        git.stream("diff", "-U0", "--no-renames", "--no-color", merge_base), limits.max_file_bytes
    )
    status = {path: letter for path, letter in _status(git, merge_base).items() if _kept(path, limits)}
    added = dict(patch.added)
    for path in (path for path in git.untracked_paths() if _kept(path, limits)):
        status[path] = "A"
        added[path] = list(enumerate((read_text(git.root, path, limits) or "").splitlines(), 1))
    return Changes(git.root, tree, status, Patch(added, patch.removed), limits)


def _kept(path: str, limits: Limits) -> bool:
    return not matches(path, limits.ignored_globs)


def _status(git: Git, merge_base: str) -> dict[str, str]:
    status: dict[str, str] = {}
    for line in git.run("diff", "--name-status", "--no-renames", merge_base).splitlines():
        letter, _, path = line.partition("\t")
        status[path] = letter[:1]
    return status

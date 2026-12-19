"""What changed, as the rules see it: files, added lines, removed lines and file text.

A rule never calls git or opens a file. In full mode every line of every file counts as added, and only the
file being read is held in memory.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.common.trees import long_form
from astronous.quality.precheck.config import Limits
from astronous.quality.precheck.git import Git
from astronous.quality.precheck.globs import matches
from astronous.quality.precheck.text import Line, is_linked, numbered_lines

_HUNK = re.compile(r"^@@ -\S+ \+(\d+)")
_ESCAPE = re.compile(rb"\\([0-7]{3}|.)")
_ESCAPED = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r"}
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
    raw = raw.split("\t")[0]
    path = _unquoted(raw) if raw.startswith('"') else raw
    return path.removeprefix(prefix) if path.startswith(prefix) else ""


def _unquoted(raw: str) -> str:
    """Undo the C-style quotes git puts around a path with a quote, a backslash or a control character."""

    def unescape(match: re.Match[bytes]) -> bytes:
        code = match[1]
        return bytes([int(code, 8)]) if len(code) == 3 else _ESCAPED.get(code, code)

    data = raw.removeprefix('"').removesuffix('"').encode(errors="surrogateescape")
    return _ESCAPE.sub(unescape, data).decode(errors="surrogateescape")


def read_text(root: Path, path: str, limits: Limits) -> str | None:
    """Return a file's text, or `None` when it is missing, behind a link, binary or over the size limit."""
    if path.lower().endswith(limits.binary_suffixes):
        return None
    file = long_form(root) / path
    try:
        if not file.is_file() or is_linked(root, path) or file.stat().st_size > limits.max_file_bytes:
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
        """Return the text of a working-tree file; empty when `read_text` does not read it."""
        return read_text(self.root, path, self.limits) or ""

    def added_lines(self, path: str) -> list[Line]:
        if self.patch is not None:
            return self.patch.added.get(path, [])
        return numbered_lines(self.read(path))

    def removed_lines(self, path: str) -> list[str]:
        return self.patch.removed.get(path, []) if self.patch is not None else []


@dataclass(frozen=True)
class Listing:
    """Which files differ from the base, before any content is read."""

    status: Mapping[str, str]
    untracked: tuple[str, ...]


def list_changes(git: Git, limits: Limits, merge_base: str) -> Listing:
    untracked = tuple(path for path in git.untracked_paths() if _is_kept(path, limits))
    tracked = {
        path: letter for path, letter in git.status_since(merge_base).items() if _is_kept(path, limits)
    }
    return Listing({**tracked, **dict.fromkeys(untracked, "A")}, untracked)


def load_changes(git: Git, limits: Limits, merge_base: str, listing: Listing) -> Changes:
    """Read the listed change since `merge_base`."""
    patch = parse_patch(git.patch_since(merge_base), limits.max_file_bytes)
    created = {path: numbered_lines(read_text(git.root, path, limits) or "") for path in listing.untracked}
    return Changes(
        git.root, _tree(git, limits), listing.status, Patch({**patch.added, **created}, patch.removed), limits
    )


def load_tree(git: Git, limits: Limits) -> Changes:
    """Describe the whole tree, as if every line had been added."""
    tree = _tree(git, limits)
    return Changes(git.root, tree, dict.fromkeys(tree, "M"), None, limits)


def _tree(git: Git, limits: Limits) -> tuple[str, ...]:
    return tuple(path for path in git.tree_paths() if _is_kept(path, limits))


def _is_kept(path: str, limits: Limits) -> bool:
    return not matches(path, limits.ignored_globs)

"""Folders of files as data: place them, fingerprint them and tell what changed.

A finished workspace was written by an agent, so nothing here follows a link it may have left behind.
"""

import difflib
import hashlib
import os
import re
import shutil
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from astronous.common.errors import ConfigError
from astronous.common.paths import may_leave
from astronous.common.trees import is_link, remove_file

MAX_DIFF_FILE_BYTES = 200_000
MAX_DIFF_CHARACTERS = 40_000
_BLOCK = 1 << 20
_DISCARD_TRIES = 5
_DISCARD_PAUSE_S = 0.1


@dataclass(frozen=True)
class Tree:
    """Files written inline, files of a folder, or both. An inline file wins."""

    files: Mapping[str, str] = field(default_factory=dict)
    folder: Path | None = None

    def place(self, root: Path) -> None:
        """Write every file below `root`, replacing what is there."""
        if self.folder:
            for path in walk(self.folder):
                shutil.copy(self.folder / path, _prepare(root, path), follow_symlinks=False)
        for path, text in self.files.items():
            _prepare(root, path).write_text(text, encoding="utf-8", newline="\n")

    def fingerprint(self) -> str:
        """Return a hash of every path, mode and content, the same in any order of reading."""
        entries = fingerprints(self.folder) if self.folder else {}
        entries |= {path: hashlib.sha256(text.encode()).hexdigest() for path, text in self.files.items()}
        return digest(*(f"{path}\0{entries[path]}" for path in sorted(entries)))

    def read(self, path: str) -> bytes:
        """Return the start of a file, or nothing when the tree does not have it."""
        if path in self.files:
            return self.files[path].encode()
        return _read_start(self.folder / path) if self.folder else b""


def digest(*parts: str) -> str:
    """Hash texts so that moving a character from one to the next changes the result."""
    total = hashlib.sha256()
    for part in parts:
        encoded = part.encode("utf-8", "surrogateescape")
        total.update(f"{len(encoded)}:".encode() + encoded)
    return total.hexdigest()


def check_relative(path: str) -> str:
    """Return a path that stays inside its folder.

    Raises:
        ConfigError: It is absolute, empty, or climbs out.
    """
    parts = PurePosixPath(path).parts
    if not parts or may_leave(path) or "\0" in path:
        raise ConfigError(f"{path!r} must be a path inside the project, such as src/file.py")
    return str(PurePosixPath(path))


def walk(root: Path, ignored_names: Iterable[str] = ()) -> Iterator[str]:
    """List files and links below a folder in a fixed order, as paths with `/`."""
    ignored = frozenset(ignored_names)
    for current, folders, names in os.walk(root):
        links = [name for name in folders if Path(current, name).is_symlink()]
        folders[:] = sorted(set(folders) - ignored - set(links))
        for name in sorted({*names, *links} - ignored):
            yield Path(current, name).relative_to(root).as_posix()


def fingerprints(root: Path, ignored_names: Iterable[str] = ()) -> dict[str, str]:
    return {path: _fingerprint(root / path) for path in walk(root, ignored_names)}


def changed_paths(before: Mapping[str, str], after: Mapping[str, str]) -> tuple[str, ...]:
    """Return added, changed and removed paths in order."""
    return tuple(sorted(path for path in {*before, *after} if before.get(path) != after.get(path)))


def describe_changes(original: Tree, root: Path, changed: Iterable[str]) -> str:
    """Return a readable difference, cut at a fixed size so one run never fills the disk."""
    pieces: list[str] = []
    size = 0
    for path in changed:
        piece = _difference(path, original.read(path), _read_start(root / path))
        pieces.append(piece)
        size += len(piece)
        if size > MAX_DIFF_CHARACTERS:
            return "".join(pieces)[:MAX_DIFF_CHARACTERS] + "\n[cut]\n"
    return "".join(pieces)


def matches_any(path: str, patterns: Iterable[str]) -> bool:
    """Tell whether a path fits a pattern: `*` stays in one folder and `**` crosses folders."""
    return any(re.fullmatch(_expression(pattern), path, re.DOTALL) for pattern in patterns)


def _expression(pattern: str) -> str:
    words = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    return "".join(words.get(part, re.escape(part)) for part in re.split(r"(\*\*/|\*\*|\*|\?)", pattern))


def _prepare(root: Path, relative: str) -> Path:
    """Return where to write, after removing any link or file on the way that would lead the write elsewhere."""
    target = root
    parts = PurePosixPath(relative).parts
    for index, part in enumerate(parts):
        target = target / part
        is_last = index == len(parts) - 1
        if is_link(target) or (target.exists() and target.is_dir() == is_last):
            remove(target)
        if not is_last:
            target.mkdir(exist_ok=True)
    return target


def remove(path: Path) -> None:
    """Delete a file, a link or a folder; a missing one is fine."""
    if path.is_dir() and not is_link(path):
        shutil.rmtree(path, onerror=_make_writable_and_retry)
    else:
        remove_file(path)


def discard(folder: Path) -> None:
    """Delete a folder nobody needs any more, as far as the system allows it."""
    for _ in range(_DISCARD_TRIES):
        shutil.rmtree(folder, onerror=_make_writable_and_retry)
        if not folder.exists():
            return
        # Windows keeps the folder of a killed program until the program is gone.
        time.sleep(_DISCARD_PAUSE_S)


def _make_writable_and_retry(function: Callable[[str], object], path: str, _error: object) -> None:
    """Git marks its objects read-only, and Windows deletes no such file."""
    with suppress(OSError):
        if not Path(path).is_symlink():
            Path(path).chmod(0o700)
        function(path)


def _fingerprint(path: Path) -> str:
    if path.is_symlink():
        return f"link:{path.readlink()}"
    if not path.is_file():
        return "special"
    total = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(_BLOCK):
            total.update(block)
    return total.hexdigest() + ("+x" if os.access(path, os.X_OK) else "")


def _read_start(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        return b""
    with path.open("rb") as stream:
        return stream.read(MAX_DIFF_FILE_BYTES + 1)


def _difference(path: str, old: bytes, new: bytes) -> str:
    if b"\0" in old + new or max(len(old), len(new)) > MAX_DIFF_FILE_BYTES:
        return f"{path}: changed, binary or too large to show\n"
    before, after = (content.decode("utf-8", "replace").splitlines() for content in (old, new))
    difference = difflib.unified_diff(before, after, f"before/{path}", f"after/{path}", lineterm="")
    return "".join(line + "\n" for line in difference) or f"{path}: changed, same text\n"

"""What a check sees of a change: its files, the lines it added, and the content of a file on demand."""

import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from astronous.common.paths import with_slashes
from astronous.common.trees import long_form
from astronous.knowledge.rulebook.system import is_link

Line = tuple[int, str]
MAX_FILE_BYTES = 20 * 1024 * 1024
_PROBE_BYTES = 4096


@dataclass(frozen=True)
class Content:
    size: int
    text: str | None
    """None for a binary file, and for one that is too large."""
    is_too_large: bool = False
    is_unreadable: bool = False
    """It is there, and the system refused to open it."""


@dataclass(frozen=True)
class Change:
    """The files that differ. `added` maps a path to its new lines; a path without an entry counts as new from top to bottom."""

    folder: Path
    paths: tuple[str, ...]
    deleted: frozenset[str]
    added: Mapping[str, tuple[Line, ...]]
    read: Callable[[str], Content | None]
    """Return a file, or None when it is a link or not a regular file."""

    def new_lines(self, path: str) -> tuple[Line, ...]:
        if path in self.added:
            return self.added[path]
        content = self.read(path)
        return numbered(content.text) if content and content.text is not None else ()


def numbered(text: str) -> tuple[Line, ...]:
    """Number the lines as Git does: only a line feed ends one."""
    lines = text.removesuffix("\n").split("\n") if text else []
    return tuple((number, line.removesuffix("\r")) for number, line in enumerate(lines, 1))


def whole_tree(folder: Path, paths: tuple[str, ...]) -> Change:
    """Treat every file as new, to see what a rule would say about the project as it is today."""
    return Change(folder, paths, frozenset(), {}, lambda path: read_content(folder, path))


def read_content(folder: Path, path: str) -> Content | None:
    """Read a file of the project. A link is not followed: it could lead outside."""
    target, names = long_form(folder) / path, PurePosixPath(with_slashes(path))
    if any(is_link(folder / parent) for parent in list(names.parents)[:-1]):
        return None
    try:
        status = target.lstat()
        if not stat.S_ISREG(status.st_mode):
            return None
        with target.open("rb") as stream:
            content = stream.read(_PROBE_BYTES)
            is_binary = b"\0" in content
            is_too_large = status.st_size > MAX_FILE_BYTES
            if not is_binary and not is_too_large:
                content += stream.read()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return Content(0, None, is_unreadable=True)
    if is_binary or is_too_large:
        return Content(status.st_size, None, is_too_large and not is_binary)
    return Content(status.st_size, content.decode("utf-8", errors="replace"))


def list_files(folder: Path) -> tuple[str, ...]:
    """List the files below a folder without following links. Hidden folders and files are skipped."""
    found: list[str] = []
    for parent, folders, files in os.walk(folder):
        folders[:] = [name for name in folders if name[0] != "." and not is_link(Path(parent, name))]
        found += [(Path(parent) / name).relative_to(folder).as_posix() for name in files if name[0] != "."]
    return tuple(sorted(found))

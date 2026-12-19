"""Reads rule files and skill folders from disk. Never follows a symbolic link and never runs what it reads."""

import hashlib
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from astronous.knowledge.rulebook.model import Problem
from astronous.knowledge.rulebook.parse import check_name
from astronous.knowledge.rulebook.system import is_link, open_plain

SKILL_FILE = "SKILL.md"
MAX_RULE_BYTES = 16 * 1024
MAX_SKILL_BYTES = 4 * 1024 * 1024
MAX_SKILL_FILES = 200
_MAX_SKILL_DEPTH = 10
_NOT_RULES = ("readme.md",)

Files = dict[str, bytes]
"""The content of one item by path, such as `rules/short-names.md` or `skills/release-notes/SKILL.md`."""


class UnreadableError(Exception):
    """One file was refused; `problem` says why. Other files are still read."""

    def __init__(self, place: str, message: str) -> None:
        super().__init__(message)
        self.problem = Problem(place, message)


@dataclass
class Found:
    """What a folder holds: whole items, and what could not be read."""

    items: dict[str, Files] = field(default_factory=dict)
    broken: dict[str, Problem] = field(default_factory=dict)
    """Key of an item that cannot be read at all."""
    ignored: list[Problem] = field(default_factory=list)
    """Files that are no item, so nobody believes they work."""


def read_plain(path: Path, place: str, limit: int) -> bytes:
    """Read a regular file of at most `limit` bytes.

    Raises:
        UnreadableError: It is a link, a device, too large, or cannot be opened.
    """
    if is_link(path):
        raise UnreadableError(place, "is a symbolic link; put a copy here")
    try:
        descriptor = open_plain(path)
    except OSError as error:
        reason = (
            "is a symbolic link; put a copy here" if is_link(path) else f"cannot be read ({error.strerror})"
        )
        raise UnreadableError(place, reason) from error
    with os.fdopen(descriptor, "rb") as stream:
        status = os.fstat(stream.fileno())
        if not stat.S_ISREG(status.st_mode):
            raise UnreadableError(place, "is not a regular file")
        content = stream.read(limit + 1) if status.st_size <= limit else b""
    if status.st_size > limit or len(content) > limit:
        raise UnreadableError(place, f"is larger than {limit // 1024} KB")
    return content


def read_rulebook(root: Path) -> Found:
    """Read `rules/*.md` and `skills/*/` below a folder. Names that start with a dot are skipped."""
    found = Found()
    for entry in _entries(root / "rules", "rules", found):
        _read_rule_entry(entry, found)
    for entry in _entries(root / "skills", "skills", found):
        if _is_folder(entry):
            _add(found, f"skills/{entry.name}", read_skill, Path(entry.path), entry.name)
        else:
            found.ignored.append(Problem(f"skills/{entry.name}", "a skill is a folder with a SKILL.md"))
    return found


SETTLE_SECONDS = 2.0


def signature(root: Path, now: float) -> tuple[object, ...]:
    """Summarize names, sizes and times below a folder, so that nothing is read again until something changed.

    A file changed in the last `SETTLE_SECONDS` also adds a digest of its content: a same-size edit within one tick of a coarse
    file clock leaves its name, size and times as they were.
    """
    seen: list[object] = []
    waiting = [root / "rules", root / "skills"]
    while waiting:
        # A folder that is missing or unreadable is reported by whoever reads it, not here.
        with suppress(OSError), os.scandir(waiting.pop()) as entries:
            seen.append("folder")
            for entry in entries:
                status = entry.stat(follow_symlinks=False)
                seen.append(
                    (entry.path, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)
                )
                if (
                    now - max(status.st_mtime_ns, status.st_ctime_ns) / 1e9 <= SETTLE_SECONDS
                    and entry.is_file()
                ):
                    seen.append(hashlib.sha256(Path(entry.path).read_bytes()).hexdigest())
                if _is_folder(entry) and entry.name[0] != ".":
                    waiting.append(Path(entry.path))
    return tuple(seen)


def read_import(source: Path) -> Found:
    """Read what a person wants to bring in: one rule file, one skill folder, or a folder with rules and skills."""
    found = Found()
    if source.name == SKILL_FILE:
        source = source.parent
    if source.is_file():
        _add_rule(found, source, source.name)
    elif (source / SKILL_FILE).exists():
        name = source.resolve().name
        _add(found, f"skills/{name}", read_skill, source, name)
    elif (source / "rules").is_dir() or (source / "skills").is_dir():
        return read_rulebook(source)
    else:
        for entry in _entries(source, "", found):
            if (Path(entry.path) / SKILL_FILE).exists():
                _add(found, f"skills/{entry.name}", read_skill, Path(entry.path), entry.name)
            else:
                _read_rule_entry(entry, found)
    return found


def read_skill(folder: Path, name: str) -> Files:
    """Read every file of a skill folder. Hidden files are left out, so they never reach an agent.

    Raises:
        UnreadableError: A link, a device or a size over the limits is inside.
    """
    files: Files = {}
    room = MAX_SKILL_BYTES
    for path in _walk(folder, f"skills/{name}"):
        place = f"skills/{name}/{path.relative_to(folder).as_posix()}"
        files[place] = read_plain(path, place, room)
        room -= len(files[place])
        if len(files) > MAX_SKILL_FILES:
            raise UnreadableError(f"skills/{name}", f"has more than {MAX_SKILL_FILES} files")
    if f"skills/{name}/{SKILL_FILE}" not in files:
        raise UnreadableError(
            f"skills/{name}/{SKILL_FILE}", "is missing; it holds `name`, `description` and the text"
        )
    return files


def _is_folder(entry: os.DirEntry[str]) -> bool:
    return entry.is_dir(follow_symlinks=False) and not is_link(Path(entry.path))


def _entries(folder: Path, place: str, found: Found) -> list[os.DirEntry[str]]:
    if place and is_link(folder):
        found.ignored.append(
            Problem(place, "is a symbolic link; put the folder itself here, or set `folder`")
        )
        return []
    try:
        with os.scandir(folder) as entries:
            return sorted((entry for entry in entries if entry.name[0] != "."), key=lambda entry: entry.name)
    except FileNotFoundError:
        return []


def _read_rule_entry(entry: os.DirEntry[str], found: Found) -> None:
    if entry.name.lower() in _NOT_RULES:
        return
    if entry.name.endswith(".md"):
        _add_rule(found, Path(entry.path), entry.name)
    elif _is_folder(entry):
        found.ignored.append(
            Problem(f"rules/{entry.name}", "folders are not read here; a rule is one .md file")
        )


def _add_rule(found: Found, path: Path, file_name: str) -> None:
    name = file_name.removesuffix(".md")
    place = f"rules/{file_name}"
    _add(found, f"rules/{name}", _read_rule, path, place)


def _read_rule(path: Path, place: str) -> Files:
    return {place: read_plain(path, place, MAX_RULE_BYTES)}


def _add(found: Found, key: str, read: Callable[[Path, str], Files], path: Path, name: str) -> None:
    if reason := check_name(key.partition("/")[2]):
        found.ignored.append(Problem(key, reason))
        return
    try:
        found.items[key] = read(path, name)
    except UnreadableError as error:
        found.broken[key] = error.problem


def _walk(folder: Path, place: str) -> Iterator[Path]:
    if place.count("/") > _MAX_SKILL_DEPTH:
        raise UnreadableError(place, "has folders inside folders too many times")
    with os.scandir(folder) as entries:
        visible = sorted((entry for entry in entries if entry.name[0] != "."), key=lambda entry: entry.name)
    for entry in visible:
        if not entry.name.isprintable():
            raise UnreadableError(place, "has a file name with control characters")
        if _is_folder(entry):
            yield from _walk(Path(entry.path), f"{place}/{entry.name}")
        else:
            yield Path(entry.path)

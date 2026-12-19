"""The journal of every change: who, when, why, and the content before and after. What is in use is read from it.

Contents are kept once, by digest, beside the journal. Nothing here checks whether a content is good; callers store
only what they accepted.
"""

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from astronous.common.files import append_line
from astronous.knowledge.rulebook.folders import Files
from astronous.knowledge.rulebook.model import Problem, RulebookError
from astronous.knowledge.rulebook.system import when_free

Snapshot = Mapping[str, str]
"""Path of each file of an item to the digest of its content."""
PERMISSION = "permission/"
"""Prefix of a journal key that holds what a person allowed to run, instead of files."""


@dataclass(frozen=True)
class Author:
    who: str
    why: str = ""


@dataclass(frozen=True)
class Entry:
    """One change, undone as a whole. Each item has its version before and after; None is absent."""

    number: int
    at: float
    who: str
    why: str
    action: str
    items: Mapping[str, Sequence[Snapshot | None]]
    undoes: int | None = None
    source: str = ""


@dataclass(frozen=True)
class InUse:
    """The result of the whole journal."""

    entries: tuple[Entry, ...] = ()
    versions: Mapping[str, Snapshot] = field(default_factory=dict)
    allowed: Mapping[str, str] = field(default_factory=dict)
    problems: tuple[Problem, ...] = ()


class History:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._journal = folder / "history.jsonl"
        self._contents = folder / "contents"

    def signature(self) -> object:
        try:
            status = self._journal.stat()
        except FileNotFoundError:
            return None
        return (status.st_ino, status.st_size, status.st_mtime_ns)

    def read(self) -> InUse:
        """Replay the journal. A line that cannot be read is reported and skipped."""
        try:
            lines = self._journal.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            return InUse()
        entries, problems = [], []
        for number, line in enumerate(lines, 1):
            try:
                entries.append(_read_entry(line))
            except (ValueError, TypeError, AttributeError):
                problems.append(
                    Problem(f"{self._journal.name}:{number}", "this change cannot be read; it is lost")
                )
        return _replay(entries, problems)

    def append(self, entry: Entry) -> None:
        if self._ends_in_a_torn_line():
            append_line(self._journal, "")
        append_line(self._journal, json.dumps(asdict(entry), ensure_ascii=False, sort_keys=True))

    def content(self, digest: str) -> bytes | None:
        """Return a kept content, or None when it is gone or is no longer what was stored."""
        try:
            content = (self._contents / digest).read_bytes()
        except FileNotFoundError:
            return None
        return content if digest_of(content) == digest else None

    def files(self, version: Snapshot) -> Files:
        """Return the content of every file of a version.

        Raises:
            RulebookError: A content is gone from the state folder.
        """
        files = {}
        for path, digest in version.items():
            content = self.content(digest)
            if content is None:
                raise RulebookError(Problem(path, "its stored version is gone; write the file again"))
            files[path] = content
        return files

    def keep(self, content: bytes) -> None:
        """Store a content once. Nobody reads it before the journal names it, and `content` checks it."""
        digest = digest_of(content)
        if self.content(digest) is None:
            self._contents.mkdir(parents=True, exist_ok=True)
            (self._contents / digest).write_bytes(content)

    def _ends_in_a_torn_line(self) -> bool:
        """A machine that lost power may leave half a line; the next one must not be glued to it."""
        try:
            with self._journal.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(size - 1, 0))
                return stream.read(1) not in (b"", b"\n")
        except FileNotFoundError:
            return False


def _read_entry(line: str) -> Entry:
    entry = Entry(**json.loads(line))
    for before, after in entry.items.values():
        if not all(version is None or isinstance(version, dict) for version in (before, after)):
            raise ValueError("a version maps paths to digests")
    return entry


def digest_of(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def write_bytes(path: Path, content: bytes) -> None:
    """Replace a file in one step. The caller holds the lock, so one temporary name is enough."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.new")
    temporary.unlink(missing_ok=True)
    with temporary.open("xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    when_free(lambda: temporary.replace(path))


def last_undoable(
    entries: Sequence[Entry], name: str = ""
) -> tuple[Entry, dict[str, Snapshot | None]] | None:
    """Find the newest change that still stands, for one item or for any, and the versions before it."""
    undone = {(entry.undoes, key) for entry in entries if entry.undoes for key in entry.items}
    for entry in reversed(entries):
        if entry.undoes is not None:
            continue
        standing: dict[str, Snapshot | None] = {
            key: versions[0]
            for key, versions in entry.items.items()
            if (entry.number, key) not in undone and _is_about(key, name)
        }
        if standing:
            return entry, standing
    return None


def _is_about(key: str, name: str) -> bool:
    plain = key.removeprefix(PERMISSION)
    return not name or name in (plain, plain.partition("/")[2])


def _replay(entries: list[Entry], problems: list[Problem]) -> InUse:
    versions: dict[str, Snapshot] = {}
    allowed: dict[str, str] = {}
    for entry in entries:
        for key, (_, after) in entry.items.items():
            if key.startswith(PERMISSION):
                allowed[key.removeprefix(PERMISSION)] = (after or {}).get("", "")
            elif after is None:
                versions.pop(key, None)
            else:
                versions[key] = after
    return InUse(tuple(entries), versions, allowed, tuple(problems))

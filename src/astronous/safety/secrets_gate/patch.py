"""Reads a unified diff into touched files and added lines with their real line numbers. Pure."""

import re
from dataclasses import dataclass, field

COMMIT_MARK = "\0"
COMMIT_DIGITS = 12
FILE_HEADER = re.compile(r"diff --git a/(.+) b/\1$|diff --git a/.+ b/(.+)$")
NEW_START = re.compile(r"\+(\d+)")


@dataclass(frozen=True)
class TouchedFile:
    commit: str
    path: str
    deleted: bool


@dataclass(frozen=True)
class AddedLine:
    commit: str
    path: str
    number: int
    text: str


@dataclass(frozen=True)
class Patch:
    touched: tuple[TouchedFile, ...]
    added: tuple[AddedLine, ...]


def parse_patch(text: str) -> Patch:
    """Read `git diff` or `git log -p` output.

    A line that starts with `COMMIT_MARK` followed by a hash names the commit of what comes next
    (`git log -p --format=%x00%H`). Removed lines are never read: the commit that added them reports them.
    """
    reader = _Reader()
    for line in text.split("\n"):
        reader.feed(line)
    return Patch(tuple(reader.touched), tuple(reader.added))


@dataclass
class _Reader:
    commit: str = ""
    path: str = ""
    in_header: bool = False
    next_number: int = 0
    touched: list[TouchedFile] = field(default_factory=list)
    added: list[AddedLine] = field(default_factory=list)

    def feed(self, line: str) -> None:
        if line.startswith(COMMIT_MARK):
            self.commit = line[1:].strip()[:COMMIT_DIGITS]
        elif line.startswith("diff --git "):
            self._start_file(line)
        elif line.startswith("@@"):
            self._start_hunk(line)
        elif self.in_header:
            self._read_header(line)
        elif line.startswith("+"):
            self.added.append(AddedLine(self.commit, self.path, self.next_number, line[1:]))
            self.next_number += 1
        elif line.startswith(" "):
            self.next_number += 1

    def _start_file(self, line: str) -> None:
        header = FILE_HEADER.match(line)
        self.path = (header.group(1) or header.group(2)).strip('"') if header else ""
        self.in_header = True
        if self.path:
            self.touched.append(TouchedFile(self.commit, self.path, deleted=False))

    def _start_hunk(self, line: str) -> None:
        self.in_header = False
        start = NEW_START.search(line)
        self.next_number = int(start.group(1)) if start else 0

    def _read_header(self, line: str) -> None:
        if line.startswith("deleted file") and self.touched:
            last = self.touched[-1]
            self.touched[-1] = TouchedFile(last.commit, last.path, deleted=True)

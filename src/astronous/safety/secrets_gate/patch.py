"""Reads a unified diff into touched files and added lines with their real line numbers. Pure."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

COMMIT_MARK = "\0"
COMMIT_DIGITS = 12
BINARY_PROBE_CHARACTERS = 8_000
UTF16_MARK = "\N{REPLACEMENT CHARACTER}" * 2
"""How the mark of a UTF-16 file looks after a lenient UTF-8 decoding."""

FILE_HEADER = re.compile(r"diff --git a/(.+) b/\1$|diff --git a/.+ b/(.+)$")
QUOTED_FILE_HEADER = re.compile(r'diff --git .+ "b/((?:[^"\\]|\\.)*)"$')
COMBINED_HEADER = re.compile(r"diff --(?:cc|combined) (.+)$")
NEW_NAME = re.compile(r"(?:rename to|copy to) (.+)$")
NEW_START = re.compile(r"\+(\d+)")
ESCAPED = re.compile(rb"\\(?:([0-7]{3})|(.))")
ESCAPED_LETTERS = {b"t": b"\t", b"n": b"\n", b"r": b"\r", b"a": b"\a", b"b": b"\b", b"f": b"\f", b"v": b"\v"}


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
    """Read a whole diff held in memory; see `PatchReader`."""
    reader = PatchReader()
    added = tuple(reader.read(text.split("\n")))
    return Patch(tuple(reader.touched), added)


class PatchReader:
    """Reads the lines of `git diff` or `git log -p`, one at a time.

    A line that starts with `COMMIT_MARK` followed by a hash names the commit of what comes next
    (`git log -p --format=%x00%H`). Removed lines are never read: the commit that added them reports them. In the combined
    diff of a merge, only lines that no parent has are added. A file with a NUL character near its start is binary and the
    rest of it is skipped, except one in UTF-16.
    """

    def __init__(self) -> None:
        self.touched: list[TouchedFile] = []
        self._commit = ""
        self._path = ""
        self._in_header = False
        self._is_binary = False
        self._is_utf16 = False
        self._characters = 0
        self._parents = 1
        self._next_number = 0

    def read(self, lines: Iterable[str]) -> Iterator[AddedLine]:
        for line in lines:
            if line.startswith(COMMIT_MARK):
                self._commit = line[1:].strip()[:COMMIT_DIGITS]
            elif line.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
                self._start_file(line.removesuffix("\r"))
            elif line.startswith("@@"):
                self._start_hunk(line)
            elif self._in_header:
                self._read_header(line.removesuffix("\r"))
            else:
                yield from self._read_content(line)

    def _read_content(self, line: str) -> Iterator[AddedLine]:
        marks = line[: self._parents]
        if not marks or "-" in marks or marks.strip(" +"):
            return
        if marks == "+" * self._parents and not self._is_binary:
            text = self._decoded(line[self._parents :])
            self._is_binary = self._characters < BINARY_PROBE_CHARACTERS and "\0" in text
            self._characters += len(text)
            if not self._is_binary:
                yield AddedLine(self._commit, self._path, self._next_number, text)
        self._next_number += 1

    def _decoded(self, text: str) -> str:
        self._is_utf16 |= self._characters == 0 and text.startswith(UTF16_MARK)
        return text.replace("\0", "") if self._is_utf16 else text

    def _start_file(self, line: str) -> None:
        self._in_header, self._is_binary, self._is_utf16, self._characters = True, False, False, 0
        self._path = _path_in_header(line)
        if self._path:
            self.touched.append(TouchedFile(self._commit, self._path, deleted=False))

    def _start_hunk(self, line: str) -> None:
        self._in_header = False
        self._parents = max(1, len(line) - len(line.lstrip("@")) - 1)
        start = NEW_START.search(line)
        self._next_number = int(start.group(1)) if start else 0

    def _read_header(self, line: str) -> None:
        if not self.touched:
            return
        renamed = NEW_NAME.match(line)
        if renamed:
            self._path = _unquoted(renamed.group(1))
            self.touched[-1] = TouchedFile(self._commit, self._path, deleted=False)
        elif line.startswith("deleted file"):
            self.touched[-1] = TouchedFile(self._commit, self._path, deleted=True)


def _path_in_header(line: str) -> str:
    quoted = QUOTED_FILE_HEADER.match(line)
    if quoted:
        return _unquoted(f'"{quoted.group(1)}"')
    combined = COMBINED_HEADER.match(line)
    if combined:
        return _unquoted(combined.group(1))
    header = FILE_HEADER.match(line)
    return (header.group(1) or header.group(2)).strip('"') if header else ""


def _unquoted(path: str) -> str:
    """Undo the C quoting Git gives a path with quotes, backslashes or control characters."""
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path
    raw = path[1:-1].encode("utf-8", "surrogateescape")
    return ESCAPED.sub(_unescaped, raw).decode("utf-8", "surrogateescape")


def _unescaped(match: re.Match[bytes]) -> bytes:
    octal, letter = match.groups()
    return bytes([int(octal, 8) & 0xFF]) if octal else ESCAPED_LETTERS.get(letter, letter)

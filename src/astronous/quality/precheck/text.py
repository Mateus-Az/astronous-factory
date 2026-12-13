"""Small text and file helpers the rules share."""

import hashlib
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

Line = tuple[int, str]
"""A line number (from 1) and its text."""

_COMMENT_OR_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*', re.DOTALL)
_CHUNK_BYTES = 1 << 16


# LIMIT: only C-style comments are known; add a comment style to the configuration when a registry needs one.
def strip_comments(text: str) -> str:
    """Blank out `//` and `/* */` comments; line breaks stay so reported line numbers stay true."""
    kept: list[str] = []
    position = copied = 0
    last_close = text.rfind("*/")
    while match := _COMMENT_OR_STRING.search(text, position):
        start, position = match.span()
        if match[0].startswith('"') or (match[0] == "/*" and last_close < position):
            continue
        if match[0] == "/*":
            position = text.index("*/", position) + 2
        kept += [text[copied:start], "\n" * text.count("\n", start, position)]
        copied = position
    return "".join([*kept, text[copied:]])


def numbered_lines(text: str) -> list[Line]:
    """Number the lines as git and editors do: only a line feed ends one."""
    lines = text.split("\n")
    if not lines[-1]:
        lines.pop()
    return [(number, line.removesuffix("\r")) for number, line in enumerate(lines, 1)]


def lines_at(text: str, offsets: Iterable[int]) -> Iterator[int]:
    """Yield the 1-based line of each character offset. Offsets must grow, so the text is walked once."""
    line, position = 1, 0
    for offset in offsets:
        line += text.count("\n", position, offset)
        position = offset
        yield line


def mentions(text: str, name: str) -> bool:
    """Tell whether `name` appears in the text on its own, not as part of a longer name."""
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def printable(text: str) -> str:
    """Replace bytes that are not UTF-8, which git allows in paths and JSON does not."""
    return text.encode(errors="replace").decode()


def is_linked(root: Path, path: str) -> bool:
    """Tell whether a path is a symbolic link or passes through one, so its content is not the repository's."""
    walked = root
    for part in Path(path).parts:
        walked = walked / part
        if walked.is_symlink():
            return True
    return (root / path).resolve() != root.resolve() / path


def file_sha256(path: Path) -> str | None:
    """Return the hex digest of a file read in chunks, or `None` when it is not a file."""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()

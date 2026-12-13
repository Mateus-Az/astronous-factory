"""Small text helpers the rules share."""

import hashlib
import re
from pathlib import Path

_COMMENT_OR_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)
_CHUNK_BYTES = 1 << 16


# LIMIT: only C-style comments are known; add a comment style to the configuration when a registry needs one.
def strip_comments(text: str) -> str:
    """Blank out `//` and `/* */` comments; line breaks stay so reported line numbers stay true."""
    return _COMMENT_OR_STRING.sub(_blank_comment, text)


def _blank_comment(match: re.Match[str]) -> str:
    token = match.group()
    return token if token.startswith('"') else "\n" * token.count("\n")


def line_of(text: str, offset: int) -> int:
    """Return the 1-based line that holds character `offset`."""
    return text.count("\n", 0, offset) + 1


def file_sha256(path: Path) -> str | None:
    """Return the hex digest of a file read in chunks, or `None` when it is not a file."""
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()

"""Path patterns: `*` stays inside a folder, `**/` crosses folders, `?` is one letter."""

import re
from collections.abc import Iterable
from functools import lru_cache


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        else:
            parts.append(_translate(pattern[index]))
            index += 1
    return re.compile("".join(parts), re.DOTALL)


def _translate(character: str) -> str:
    if character == "*":
        return "[^/]*"
    if character == "?":
        return "[^/]"
    return re.escape(character)


def matches(path: str, patterns: Iterable[str]) -> bool:
    """Tell whether `path` (relative, with `/`) fits any pattern."""
    return any(_compile(pattern).fullmatch(path) for pattern in patterns)


def select(paths: Iterable[str], patterns: Iterable[str]) -> list[str]:
    """Keep the paths that fit any pattern, in sorted order."""
    patterns = tuple(patterns)
    return sorted(path for path in paths if matches(path, patterns))

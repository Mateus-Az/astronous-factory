"""Path patterns: `*` stays inside a folder, `**` crosses folders, `[ab]` and `?` as usual. Pure."""

import re
from functools import lru_cache


@lru_cache(maxsize=512)
def _compile(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        index = _translate(pattern, index, parts)
    return re.compile("".join(parts) + r"\Z")


def _translate(pattern: str, index: int, parts: list[str]) -> int:
    if pattern.startswith("**/", index):
        parts.append("(?:.*/)?")
        return index + 3
    if pattern.startswith("**", index):
        parts.append(".*")
        return index + 2
    char = pattern[index]
    if char == "[":
        end = pattern.find("]", index + 2)
        if end != -1:
            parts.append(pattern[index : end + 1])
            return end + 1
    parts.append({"*": "[^/]*", "?": "[^/]"}.get(char) or re.escape(char))
    return index + 1


def matches(pattern: str, path: str) -> bool:
    """Tell whether a relative path with `/` separators fits the pattern."""
    return _compile(pattern).match(path) is not None

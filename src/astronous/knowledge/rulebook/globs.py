"""Path patterns: `*` and `?` stay inside a folder, `**` crosses folders, and a plain path covers what is under it.

Matching takes bounded time for any pattern that `check_pattern` accepts. Brackets are ordinary characters.
"""

import re
from collections.abc import Callable, Sequence
from functools import lru_cache

from astronous.common.paths import with_slashes

_MAX_LENGTH = 300
_MAX_DOUBLE_STARS = 3
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ANYTHING = "\x01"


def check_pattern(pattern: str) -> str:
    """Return what is wrong with a pattern, or an empty text. A pattern never points outside the project."""
    parts = pattern.removeprefix("./").removesuffix("/").split("/")
    if pattern.startswith(("/", "~")) or ".." in parts or "\\" in pattern:
        return "must stay inside the project: relative, with `/`, without `..`"
    if _CONTROL.search(pattern) or "" in parts or "." in parts:
        return "is not a path pattern; write it like src/ui/**"
    if any("**" in part and part != "**" for part in parts):
        return "uses ** beside other characters; write src/**/*.ts, not src/**.ts"
    if len(pattern) > _MAX_LENGTH or parts.count("**") > _MAX_DOUBLE_STARS:
        return f"is too long or has more than {_MAX_DOUBLE_STARS} `**`"
    return ""


def matches(pattern: str, path: str) -> bool:
    """Tell whether a file of the project fits the pattern."""
    return _compile(pattern).fullmatch(with_slashes(path)) is not None


def depth(pattern: str) -> int:
    """Count the folders and names a pattern fixes: the deeper one is the more specific."""
    return sum(part != "**" for part in _parts(pattern))


@lru_cache(maxsize=65536)
def overlaps(pattern: str, area: str) -> bool:
    """Tell whether some file could fit both. `area` may be a file, a folder or a pattern."""
    return _meet(_parts(pattern), _parts(area), "**", _names_meet)


def covers(pattern: str, area: str) -> bool:
    """Tell whether every file of `area` surely fits the pattern. A last name with a dot is taken as a file."""
    plain = with_slashes(area).removeprefix("./")
    is_file = "*" not in plain and "." in plain.rpartition("/")[2]
    parts = plain.split("/") if is_file else _parts(area)
    deep = "/".join([_ANYTHING] * 3)
    sample = "/".join(deep if part == "**" else part.replace("*", _ANYTHING) for part in parts)
    return matches(pattern, sample)


@lru_cache(maxsize=16384)
def _parts(pattern: str) -> tuple[str, ...]:
    plain = with_slashes(pattern).removeprefix("./")
    if plain.endswith("/"):
        plain += "**"
    elif "*" not in plain and "?" not in plain:
        plain += "/**"
    return tuple(plain.split("/"))


@lru_cache(maxsize=16384)
def _compile(pattern: str) -> re.Pattern[str]:
    parts = _parts(pattern)
    written = ""
    for part in parts[:-1]:
        written += "(?:[^/]+/)*" if part == "**" else _name(part) + "/"
    if parts[-1] != "**":
        written += _name(parts[-1])
    else:
        written = written.removesuffix("/") + "(?:/.*)?" if written.endswith("/") else written + ".*"
    return re.compile(written, re.DOTALL)


def _name(part: str) -> str:
    """Translate one name. Atomic groups keep many stars from taking exponential time."""
    pieces = [re.escape(piece).replace(r"\?", "[^/]") for piece in part.split("*")]
    if len(pieces) == 1:
        return pieces[0]
    middle = "".join(f"(?>[^/]*?{piece})" for piece in pieces[1:-1] if piece)
    return f"{pieces[0]}{middle}[^/]*{pieces[-1]}"


def _names_meet(one: str, other: str) -> bool:
    if "*" in one or "*" in other or "?" in one or "?" in other:
        return _meet(one, other, "*", lambda a, b: a == b or "?" in (a, b))
    return one == other


def _meet(one: Sequence[str], other: Sequence[str], star: str, same: Callable[[str, str], bool]) -> bool:
    """Walk both sequences together; a star stands for any number of the other's elements."""
    waiting, seen = [(0, 0)], {(0, 0)}
    while waiting:
        i, j = waiting.pop()
        if i == len(one) and j == len(other):
            return True
        left = one[i] if i < len(one) else None
        right = other[j] if j < len(other) else None
        for down, across in _moves(left, right, star, same):
            step = (i + down, j + across)
            if step not in seen:
                seen.add(step)
                waiting.append(step)
    return False


def _moves(
    left: str | None, right: str | None, star: str, same: Callable[[str, str], bool]
) -> list[tuple[int, int]]:
    """Return how far each sequence may advance from these two elements; None is the end of one."""
    if star in (left, right):
        # A star may end here, or take one more element of the other side.
        return [move for move, element in (((1, 0), left), ((0, 1), right)) if element is not None]
    return [(1, 1)] if left is not None and right is not None and same(left, right) else []

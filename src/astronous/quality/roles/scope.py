"""Which files a diff touches outside the areas a piece of work declared."""

import re
from collections.abc import Iterable, Iterator
from fnmatch import fnmatchcase

_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_ESCAPE = re.compile(rb"\\([0-3][0-7]{2}|.)", re.DOTALL)
_SIMPLE_ESCAPES = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"a": b"\a", b"b": b"\b", b"f": b"\f", b"v": b"\v"}
_GIT_HEADER = "diff --git "
_HEADER_NAMES = ("+++ ", "rename to ", "copy to ")


def touched_files(diff: str) -> list[str]:
    """Return the paths a diff changes, in order, once each.

    A path with spaces, or one Git quotes (non-ASCII bytes, tabs, quotes), is read whole. A rename counts by its new path.
    """
    return list(dict.fromkeys(_file_paths(diff)))


def out_of_scope(diff: str, areas: tuple[str, ...]) -> list[str]:
    """Return touched files that match none of `areas`; no areas means nothing is out of scope."""
    return outside(touched_files(diff), areas)


def outside(paths: Iterable[str], areas: tuple[str, ...]) -> list[str]:
    """Return the paths that match none of `areas`; no areas means that every path may change.

    An area is a glob, or the path of a file or of a directory, which covers everything below it.
    """
    if not areas:
        return []
    patterns = tuple(area for area in areas if any(char in area for char in "*?["))
    files = set(areas).difference(patterns)
    directories = {f"{area.rstrip('/')}/" for area in files}
    lengths = {len(directory) for directory in directories}
    return [
        path
        for path in paths
        if path not in files
        and not any(path[:length] in directories for length in lengths)
        and not any(fnmatchcase(path, pattern) for pattern in patterns)
    ]


def _file_paths(diff: str) -> Iterator[str]:
    """Yield one path per file. Header lines name it better than the first one; a plain diff has no first one."""
    path: str | None = None
    in_header = in_git = False
    previous = ""
    for line in (text.rstrip("\r") for text in diff.split("\n")):
        if line.startswith(_GIT_HEADER):
            if path:
                yield path
            path, in_header, in_git = _header_path(line[len(_GIT_HEADER) :]), True, True
        elif line.startswith("@@"):
            in_header = False
        elif in_header and line.startswith(_HEADER_NAMES):
            path = _named_path(line) or path
        elif not in_git and not in_header and line.startswith("+++ ") and previous.startswith("--- "):
            if path:
                yield path
            path = _named_path(line) or _named_path(previous)
        previous = line
    if path:
        yield path


def _named_path(line: str) -> str | None:
    if line.startswith(("+++ ", "--- ")):
        text = _value(line[4:])
        return None if text == "/dev/null" else text.removeprefix("b/" if line[0] == "+" else "a/")
    return _value(line.partition(" to ")[2])


def _header_path(rest: str) -> str:
    """Return the new path of a `diff --git <old> <new>` line, quoted or not."""
    first = _QUOTED.match(rest)
    if first:
        return _value(rest[first.end() :].lstrip()).removeprefix("b/")
    quoted = rest.find(' "b/')
    if quoted >= 0:
        return _value(rest[quoted + 1 :]).removeprefix("b/")
    half = (len(rest) - 1) // 2
    if rest[:2] == "a/" and rest[half] == " " and rest[2:half] == rest[half + 3 :]:
        return rest[half + 3 :]
    if rest[half] == " " and rest[:half] == rest[half + 1 :]:  # `diff.noprefix`: both names are the same
        return rest[:half]
    return rest[rest.rfind(" b/") + 3 :]


def _value(text: str) -> str:
    text = text.partition("\t")[0]
    return _unquote(text) if _QUOTED.fullmatch(text) else text


def _unquote(quoted: str) -> str:
    def decode(match: re.Match[bytes]) -> bytes:
        code = match[1]
        return bytes([int(code, 8)]) if len(code) == 3 and code.isdigit() else _SIMPLE_ESCAPES.get(code, code)

    return _ESCAPE.sub(decode, quoted[1:-1].encode()).decode("utf-8", "replace")

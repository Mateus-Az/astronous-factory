"""Which files a diff touches outside the areas a piece of work declared."""

import re
from fnmatch import fnmatchcase

# LIMIT: paths with spaces are not recognized; lift it if a project needs them.
_HEADER = re.compile(r"^(?:diff --git a/\S+ b/(\S+)|\+\+\+ b/(\S+))", re.MULTILINE)


def touched_files(diff: str) -> list[str]:
    """Return the paths named in the diff headers, in order, once each."""
    paths = (first or second for first, second in _HEADER.findall(diff))
    return list(dict.fromkeys(paths))


def out_of_scope(diff: str, areas: tuple[str, ...]) -> list[str]:
    """Return touched files that match none of `areas`; no areas means nothing is out of scope.

    An area is a glob, or a directory prefix when it ends with a slash.
    """
    if not areas:
        return []
    return [path for path in touched_files(diff) if not any(_matches(path, area) for area in areas)]


def _matches(path: str, area: str) -> bool:
    return fnmatchcase(path, area) or (area.endswith("/") and path.startswith(area))

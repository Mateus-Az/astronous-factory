"""Normalizes and classifies POSIX and Windows paths (`C:\\`, `\\\\server\\share`) without touching the file system.

Pure string logic: it never reads the disk, never resolves links and never judges policy.
"""

from __future__ import annotations

import posixpath
import re

_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:(?:[/\\]|$)")
_UNC_PREFIX = re.compile(r"^(?:\\\\|//)[^/\\]+(?:[/\\][^/\\]+)?(?:[/\\]|$)")
_UNC_ROOT = re.compile(r"^//[^/]+(?:/[^/]+)?$")
_MOUNTED_DRIVE = re.compile(r"/([A-Za-z])(?:/|$)")
_DRIVE_ROOT = re.compile(r"^[a-z]:/$")
_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".com")


def is_drive_path(path: str) -> bool:
    """Tell whether `path` starts with a Windows drive letter such as `C:\\` or `C:`."""
    return _DRIVE_PREFIX.match(path) is not None


def is_unc_path(path: str) -> bool:
    """Tell whether `path` is a Windows UNC share path such as `\\\\server\\share`."""
    return _UNC_PREFIX.match(path) is not None


def is_windows_abs(path: str) -> bool:
    """Tell whether `path` is an absolute Windows path (drive or UNC)."""
    return is_drive_path(path) or is_unc_path(path)


def is_abs(path: str) -> bool:
    """Tell whether `path` is absolute in either POSIX or Windows syntax."""
    return posixpath.isabs(path) or is_windows_abs(path)


def is_case_insensitive(path: str) -> bool:
    """Tell whether `path` uses a Windows root whose file system compares names without regard to case."""
    return is_windows_abs(path)


def to_slashes(path: str) -> str:
    """Replace backslashes with forward slashes and lowercase a leading Windows drive letter."""
    slashed = path.replace("\\", "/")
    if len(slashed) >= 2 and slashed[1] == ":" and slashed[0].isalpha():
        return slashed[0].lower() + slashed[1:]
    return slashed


def normalize(path: str) -> str:
    """Return a canonical forward-slash form for a POSIX or Windows path.

    Drive roots become `c:/`, UNC paths keep their leading `//`, and POSIX paths follow `posixpath.normpath`.
    """
    if not path:
        return ""
    slashed = to_slashes(path)
    if is_drive_path(slashed):
        drive = slashed[:2]
        rest = slashed[2:]
        if not rest or rest == "/":
            return f"{drive}/"
        normalized = posixpath.normpath("/" + rest.lstrip("/"))
        return f"{drive}{normalized}"
    if slashed.startswith("//"):
        trimmed = slashed.lstrip("/")
        if not trimmed:
            return "/"
        normalized = posixpath.normpath("/" + trimmed)
        return "/" + normalized
    return posixpath.normpath(slashed)


def join(base: str, path: str) -> str:
    """Join `base` and `path` without collapsing `..`, preserving link traversal for the resolver."""
    if not path:
        return to_slashes(base)
    slashed_path = to_slashes(path)
    if is_windows_abs(slashed_path):
        if len(slashed_path) == 2 and slashed_path[1] == ":":
            return f"{slashed_path}/"
        return slashed_path
    slashed_base = to_slashes(base)
    if slashed_path.startswith("/"):
        if not is_drive_path(slashed_base):
            return slashed_path
        # Git Bash writes `C:/` as `/c/`.
        if mounted := _MOUNTED_DRIVE.match(slashed_path):
            return f"{mounted[1].lower()}:/{slashed_path[3:]}"
        return f"{slashed_base[:2]}{slashed_path}"
    return posixpath.join(slashed_base, slashed_path)


def is_root(path: str) -> bool:
    """Tell whether a normalized `path` is `/`, a Windows drive root (`c:/`), or a UNC share root."""
    return path == "/" or _DRIVE_ROOT.fullmatch(path) is not None or _UNC_ROOT.fullmatch(path) is not None


def basename(path: str) -> str:
    """Return the final path component across both `/` and `\\` separators."""
    slashed = to_slashes(path).rstrip("/")
    return posixpath.basename(slashed)


def command_name(word: str) -> str:
    """Return the lowercased command name without directory prefix or Windows executable suffix."""
    name = basename(word).casefold()
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name

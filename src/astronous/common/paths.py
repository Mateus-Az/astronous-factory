"""Where the factory keeps its data. Nothing essential lives in a temporary directory."""

import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath

_PACKAGES = Path(__file__).parents[2]
_WINDOWS_PLACE = re.compile(r"[A-Za-z]:[\\/]|\\\\")


def with_slashes(path: str) -> str:
    """Spell a path of this system the way Git does. On POSIX a backslash is part of a name, so nothing changes."""
    return path.replace(os.sep, "/")


def comparable(path: str) -> str:
    """Spell an absolute path so that two spellings of one place are equal: Windows ignores case and the separator."""
    spelled = path.replace("\\", "/").rstrip("/")
    return spelled.casefold() if _WINDOWS_PLACE.match(path) else spelled


def same_place(path: str) -> str:
    """Spell a relative path so that two spellings of one file of this system are equal."""
    if sys.platform != "win32":
        return path
    return "/".join(name.rstrip(". ") or name for name in path.replace("\\", "/").split("/")).casefold()


def may_leave(path: str) -> bool:
    """Tell whether a path written in a file could lead out of the folder it belongs to, on any system."""
    windows = PureWindowsPath(path)
    return PurePosixPath(path).is_absolute() or bool(windows.drive or windows.root) or ".." in windows.parts


def spellings(place: str) -> tuple[str, ...]:
    """Return how programs write a path of this system: on Windows also with `/`, and with the `\\\\` of JSON."""
    if sys.platform != "win32":
        return (place,)
    return tuple(dict.fromkeys((place, place.replace("\\", "/"), place.replace("\\", "\\\\"))))


def own_command(module: str) -> tuple[str, ...]:
    """Return how to run a module of this installation from any environment, also from a checkout nobody installed.

    `-P` keeps the folder where it starts out of the module path, where a project could hide another package.
    """
    if sys.platform == "win32":
        launcher = Path(__file__).with_name("launcher.py")
        return (sys.executable, "-P", str(launcher), f"astronous.{module}")
    return ("env", f"PYTHONPATH={_PACKAGES}", sys.executable, "-P", "-m", f"astronous.{module}")


def home(environ: Mapping[str, str] = os.environ) -> Path:
    """Return the data directory: `$ASTRONOUS_HOME`, or `~/.astronous`."""
    return Path(environ.get("ASTRONOUS_HOME") or Path.home() / ".astronous")


def config_path(module: str, environ: Mapping[str, str] = os.environ) -> Path:
    """Return the user's configuration file for a module."""
    return home(environ) / "config" / f"{module}.yaml"

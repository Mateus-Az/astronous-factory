"""The environment of prepare commands and agents, and the caches each of them may use.

Shared caches are written only by the prepare commands of the project's base. A commit that may come from an agent
never writes to them, because the next agent would read what it left.
"""

import os
from collections.abc import Iterator, Mapping
from pathlib import Path

from astronous.common.trees import long_form, walk
from astronous.execution.system import (
    SYSTEM_VARIABLES,
    TEMPORARY_VARIABLES,
    allow_new_files,
    occupied_bytes,
    refuse_new_files,
)
from astronous.execution.workspaces.model import CacheAccess, Project

_ALWAYS = (
    *("PATH", "HOME", "USER", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"),
    *("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"),
    *SYSTEM_VARIABLES,
)
_WRITE = 0o222


def command_environment(project: Project, environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """Return what a prepare command sees: no variable of the factory reaches it unless the person names it."""
    kept = {name: environ[name] for name in (*_ALWAYS, *project.inherit) if name in environ}
    return {**kept, **project.environment}


def private_environment(project: Project, folder: Path) -> dict[str, str]:
    """Give every cache, and temporary files, a folder that disappears with the copy."""
    places = {name: folder / "cache" / name for name in project.caches} | dict.fromkeys(
        TEMPORARY_VARIABLES, folder / "tmp"
    )
    for place in places.values():
        place.mkdir(parents=True, exist_ok=True)
    return {name: str(place) for name, place in places.items()}


class SharedCaches:
    """The caches of one project that only trusted prepare commands write."""

    def __init__(self, root: Path, project: Project) -> None:
        self.root = root / project.name
        self._project = project

    def open(self) -> dict[str, str]:
        """Allow writing and return the variables. The caller holds the project's lock."""
        for name in self._project.caches:
            (self.root / name).mkdir(parents=True, exist_ok=True)
        allow_new_files(self.root)
        _set_write(self.root, allowed=True)
        return {name: str(self.root / name) for name in self._project.caches}

    def close(self) -> int:
        """Remove write permission and return the size in bytes."""
        size = _set_write(self.root, allowed=False)
        refuse_new_files(self.root)
        return size

    def for_agent(self) -> dict[str, str]:
        """Return the variables of the caches an agent may read."""
        readable = [name for name, access in self._project.caches.items() if access is CacheAccess.READ_ONLY]
        return {name: str(self.root / name) for name in readable if (self.root / name).is_dir()}


def _set_write(root: Path, *, allowed: bool) -> int:
    size = 0
    for path in _walk(root):
        status = path.lstat()
        size += occupied_bytes(status)
        # A file with a second link is also part of a prepared tree, where it must keep its permissions.
        if path.is_dir() or status.st_nlink == 1:
            mode = status.st_mode & 0o7777
            path.chmod(mode | 0o200 if allowed else mode & ~_WRITE)
    return size


def _walk(root: Path) -> Iterator[Path]:
    """Yield the root, then every folder and regular file below it, following no link."""
    if not root.is_dir():
        return
    yield root
    root = long_form(root)
    for folder, _, files in walk(root):
        if folder != str(root):
            yield Path(folder)
        for name in files:
            path = Path(folder, name)
            if path.is_file() and not path.is_symlink():
                yield path

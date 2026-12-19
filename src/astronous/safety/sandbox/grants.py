"""Turns what a task asks for into mounts, and refuses what is never granted. It reads paths and changes nothing."""

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from astronous.safety.sandbox.errors import SandboxError
from astronous.safety.sandbox.model import Mount, Role, Task


@dataclass(frozen=True)
class Refusals:
    """`hidden` is refused in both directions; `never_whole` only as itself or inside a wider grant."""

    hidden: tuple[Path, ...]
    never_whole: tuple[Path, ...]

    def check(self, path: Path) -> None:
        if path == path.parent:
            raise SandboxError(f"{path} is a filesystem root; grant only the folder the task needs")
        for hidden in _spellings(self.hidden):
            if path.is_relative_to(hidden) or hidden.is_relative_to(path):
                raise SandboxError(
                    f"{path} would show {hidden}, which is never granted; grant a smaller folder"
                )
        for whole in _spellings(self.never_whole):
            if whole.is_relative_to(path):
                raise SandboxError(f"{path} holds {whole}; grant only the folder the task needs")


@dataclass(frozen=True)
class Grants:
    workspace: Path
    mounts: tuple[Mount, ...]
    watched: tuple[Path, ...]
    """Protected paths that do not exist yet, so nothing can be mounted over them."""


def resolve_grants(task: Task, role: Role, refusals: Refusals) -> Grants:
    """Return every mount, parents before children, so the most specific one wins.

    Raises:
        SandboxError: A path is missing, is never granted, or leaves the workspace through a symbolic link.
    """
    workspace = _absolute(task.workspace)
    if not workspace.is_dir():
        raise SandboxError(f"the workspace {workspace} is not a folder")
    mounts = {workspace: _grant(workspace, workspace, role.writes_workspace, refusals)}
    for path in task.readable:
        mounts[_absolute(path)] = _grant(_absolute(path), workspace, False, refusals)
    for path in task.writable:
        mounts[_absolute(path)] = _grant(_absolute(path), workspace, True, refusals)
    watched = []
    if role.writes_workspace:
        for name in role.protected:
            found = _protect(workspace, Path(name))
            mounts.update(
                {mount.target: mount for mount in found if mount.target not in mounts or not mount.writable}
            )
            if not os.path.lexists(workspace / name) and not any(not mount.writable for mount in found):
                watched.append(workspace / name)
    ordered = sorted(mounts.values(), key=lambda mount: (len(mount.target.parts), mount.target))
    return Grants(workspace, tuple(ordered), tuple(watched))


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(path))  # noqa: PTH100  Path.absolute keeps "..", Path.resolve follows links


def _grant(path: Path, workspace: Path, writable: bool, refusals: Refusals) -> Mount:
    try:
        source = path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise SandboxError(f"cannot grant {path}: {error}") from error
    if path.is_relative_to(workspace) and not source.is_relative_to(workspace.resolve()):
        raise SandboxError(f"{path} is a symbolic link that leaves the workspace")
    refusals.check(path)
    refusals.check(source)
    return Mount(source, path, writable)


def _protect(workspace: Path, name: Path) -> list[Mount]:
    """Return a read-only mount over a protected path, and a mount over each folder above it.

    A folder that only holds a mount can still be renamed, and a new one put in its place; a mounted folder cannot.
    When a part of the path is a file, as `.git` is in a worktree, that file is what gets protected.
    """
    mounts = []
    current = workspace
    for position, part in enumerate(name.parts):
        current = current / part
        if current.is_symlink():
            raise SandboxError(
                f"{current} is protected and is a symbolic link; replace it with the real path"
            )
        if not current.exists():
            break
        last = position == len(name.parts) - 1 or not current.is_dir()
        mounts.append(Mount(current.resolve(), current, writable=not last))
        if last:
            break
    return mounts


def _spellings(paths: Iterable[Path]) -> list[Path]:
    """Return each path as written and as it really is, so a linked home cannot dodge the list."""
    return sorted({spelling for path in paths for spelling in (path, Path(os.path.realpath(path)))})

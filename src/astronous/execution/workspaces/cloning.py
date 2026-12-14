"""Copies, corrects and removes whole trees. Shares content on disk when the file system can, and really copies when not.

Hard links are never made: a write through one would change every copy.
"""

import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

from astronous.execution.workspaces.model import WorkspaceError

_FICLONE = 0x40049409
"""Linux request that makes a file share the content of another until one of them changes."""
_TEXT_LIMIT = 8 * 1024 * 1024


def can_share(folder: Path) -> bool:
    """Try one small file, because the name of a file system does not tell."""
    source, target = folder / ".share-source", folder / ".share-target"
    try:
        source.write_bytes(b"x" * 8192)
        return _share(source, target)
    finally:
        source.unlink(missing_ok=True)
        target.unlink(missing_ok=True)


def copy_tree(source: Path, target: Path, *, shares: bool) -> int:
    """Copy a tree with its links, modes and times. Returns the bytes written, without what is shared."""
    written = 0

    def copy_file(origin: str, destination: str) -> str:
        nonlocal written
        if shares and _share(Path(origin), Path(destination)):
            shutil.copystat(origin, destination)
            return destination
        written += Path(origin).stat().st_size
        return str(shutil.copy2(origin, destination))

    try:
        shutil.copytree(source, target, symlinks=True, copy_function=copy_file)
    except (OSError, shutil.Error) as error:
        raise WorkspaceError(f"{source} could not be copied: {str(error)[:400]}") from error
    return written


def size_of(tree: Path) -> int:
    """Return the bytes the tree occupies, counting shared content as its own."""
    return sum(path.lstat().st_blocks * 512 for path in _entries(tree))


def find_mentions(tree: Path, place: str) -> tuple[list[str], int]:
    """Find what names an absolute path: installers write it in scripts, settings and links.

    Returns:
        The links and text files that `correct_mentions` can rewrite, and how many other files it cannot.
    """
    needle, correctable, fixed = os.fsencode(place), [], 0
    for path in _entries(tree):
        if path.is_symlink():
            if needle in os.fsencode(path.readlink()):
                correctable.append(str(path.relative_to(tree)))
            continue
        if not path.is_file() or not _contains(path, needle):
            continue
        if path.stat().st_size <= _TEXT_LIMIT and b"\0" not in path.read_bytes():
            correctable.append(str(path.relative_to(tree)))
        else:
            fixed += 1
    return sorted(correctable), fixed


def correct_mentions(tree: Path, names: list[str], old: str, new: str) -> None:
    """Make the links and files name the folder they are in now."""
    for name in names:
        path = tree / name
        if path.is_symlink():
            target = str(path.readlink()).replace(old, new)
            path.unlink()
            path.symlink_to(target)
            continue
        status = path.stat()
        path.chmod(status.st_mode | 0o200)
        path.write_bytes(path.read_bytes().replace(os.fsencode(old), os.fsencode(new)))
        path.chmod(status.st_mode)


def remove_tree(tree: Path) -> bool:
    """Delete a tree, even with folders that forbid it. Returns False when something is still there."""
    if tree.is_symlink():
        tree.unlink()
        return True
    shutil.rmtree(tree, ignore_errors=True)
    if not tree.exists():
        return True
    for folder, names, _ in os.walk(tree):
        for path in (Path(folder), *(Path(folder, name) for name in names)):
            if not path.is_symlink():
                _allow_changes(path)
    shutil.rmtree(tree, ignore_errors=True)
    return not tree.exists()


def _allow_changes(folder: Path) -> None:
    try:
        folder.chmod(0o700)
    except OSError:
        return  # Someone else's folder, or one that just went away; the caller sees what is left.


def _share(origin: Path, destination: Path) -> bool:
    if sys.platform != "linux":
        return False
    import fcntl

    with origin.open("rb") as source, destination.open("wb") as target:
        try:
            fcntl.ioctl(target, _FICLONE, source.fileno())
        except OSError:
            return False
    return True


def _contains(path: Path, needle: bytes) -> bool:
    tail = b""
    with path.open("rb") as stream:
        while block := stream.read(1 << 20):
            if needle in tail + block:
                return True
            tail = block[-len(needle) :]
    return False


def _entries(tree: Path) -> Iterator[Path]:
    for folder, folders, files in os.walk(tree):
        yield from (Path(folder, name) for name in files)
        yield from (Path(folder, name) for name in folders if Path(folder, name).is_symlink())

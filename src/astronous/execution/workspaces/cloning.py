"""Copies, corrects and removes whole trees. Shares content on disk when the file system can, and really copies when not.

Hard links are never made: a write through one would change every copy. Paths go through `long_form`, so a tree deeper
than 260 characters works on Windows too.
"""

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

from astronous.common.paths import spellings
from astronous.common.trees import is_link, long_form, walk
from astronous.execution.system import COPYTREE_KEEPS_LINKS, make_link, occupied_bytes, share_content
from astronous.execution.workspaces.model import WorkspaceError

_TEXT_LIMIT = 8 * 1024 * 1024


def can_share(folder: Path) -> bool:
    """Try one small file, because the name of a file system does not tell."""
    source, target = folder / ".share-source", folder / ".share-target"
    try:
        source.write_bytes(b"x" * 8192)
        return share_content(source, target)
    finally:
        source.unlink(missing_ok=True)
        target.unlink(missing_ok=True)


def copy_tree(source: Path, target: Path, *, shares: bool) -> int:
    """Copy a tree with its links, modes and times. Returns the bytes written, without what is shared."""
    written, source, target = 0, long_form(source), long_form(target)
    links: list[Path] = []

    def copy_file(origin: str, destination: str) -> str:
        nonlocal written
        if shares and share_content(Path(origin), Path(destination)):
            shutil.copystat(origin, destination)
            return destination
        written += Path(origin).stat().st_size
        return str(shutil.copy2(origin, destination))

    def leave_links(folder: str, names: list[str]) -> set[str]:
        found = {name for name in names if is_link(Path(folder, name))}
        links.extend(Path(folder, name) for name in found)
        return found

    ignore = None if COPYTREE_KEEPS_LINKS else leave_links
    try:
        shutil.copytree(source, target, symlinks=True, ignore=ignore, copy_function=copy_file)
        for link in links:
            make_link(target / link.relative_to(source), str(link.readlink()), link.lstat())
    except (OSError, shutil.Error) as error:
        raise WorkspaceError(f"{source} could not be copied: {str(error)[:400]}") from error
    return written


def size_of(tree: Path) -> int:
    """Return the bytes the tree occupies, counting shared content as its own."""
    return sum(occupied_bytes(path.lstat()) for path in _entries(long_form(tree)))


def find_mentions(tree: Path, place: str) -> tuple[list[str], int]:
    """Find what names an absolute path: installers write it in scripts, settings and links.

    Returns:
        The links and text files that `correct_mentions` can rewrite, and how many other files it cannot.
    """
    needles, correctable, fixed, tree = _bytes_of(place), [], 0, long_form(tree)
    for path in _entries(tree):
        if is_link(path):
            if any(needle in os.fsencode(path.readlink()) for needle in needles):
                correctable.append(path.relative_to(tree).as_posix())
            continue
        if not path.is_file() or not _contains(path, needles):
            continue
        if path.stat().st_size <= _TEXT_LIMIT and b"\0" not in path.read_bytes():
            correctable.append(path.relative_to(tree).as_posix())
        else:
            fixed += 1
    return sorted(correctable), fixed


def correct_mentions(tree: Path, names: list[str], old: str, new: str) -> None:
    """Make the links and files name the folder they are in now."""
    for name in names:
        path = long_form(tree) / name
        if is_link(path):
            target, kind = str(path.readlink()).replace(old, new), path.lstat()
            path.unlink()
            make_link(path, target, kind)
            continue
        status = path.stat()
        path.chmod(status.st_mode | 0o200)
        content = path.read_bytes()
        for before, after in zip(_bytes_of(old), _bytes_of(new), strict=True):
            content = content.replace(before, after)
        path.write_bytes(content)
        path.chmod(status.st_mode)


def _bytes_of(place: str) -> list[bytes]:
    return [os.fsencode(spelled) for spelled in spellings(place)]


def _contains(path: Path, needles: list[bytes]) -> bool:
    tail, longest = b"", max(map(len, needles))
    with path.open("rb") as stream:
        while block := stream.read(1 << 20):
            if any(needle in tail + block for needle in needles):
                return True
            tail = (tail + block)[-longest:]
    return False


def _entries(tree: Path) -> Iterator[Path]:
    for folder, folders, files in walk(tree):
        yield from (Path(folder, name) for name in files)
        yield from (Path(folder, name) for name in folders if is_link(Path(folder, name)))

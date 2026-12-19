"""Walks and deletes folders that Git, an agent or a package manager wrote, on POSIX and on Windows.

Windows refuses to delete a read-only file and one that somebody holds open, and it has junctions, which are links that
the standard library takes for folders.
"""

import os
import shutil
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path

if sys.platform == "win32":
    HELD_FILE_PAUSES_S: tuple[float, ...] = (0.05, 0.2, 0.5, 1.0, 2.0)
    """A program that just ended, a virus scanner or an indexer can hold a file for a moment."""
    EXTENDED, EXTENDED_SHARE = "\\\\?\\", "\\\\?\\UNC\\"

    def long_form(path: Path) -> Path:
        """Return the absolute form of a path that has no 260-character limit, whatever the registry says."""
        text = str(path)
        if text.startswith(EXTENDED):
            return path
        # This form is taken literally, so `..` and `/` have to be resolved before.
        text = os.path.abspath(text)  # noqa: PTH100 - `resolve` would follow a link
        return Path(EXTENDED_SHARE + text[2:] if text.startswith("\\\\") else EXTENDED + text)

    def is_junction(status: os.stat_result) -> bool:
        return status.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT

    def is_link(path: Path) -> bool:
        """Tell whether the path is a symbolic link or a junction, without following it."""
        try:
            status = path.lstat()
        except OSError:
            return False
        return stat.S_ISLNK(status.st_mode) or is_junction(status)

    def walk(root: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        """Walk a tree without entering a link. `os.walk` enters junctions before Python 3.12."""
        for folder, folders, files in os.walk(root):
            yield folder, folders, files
            folders[:] = [name for name in folders if not is_link(Path(folder, name))]

    def make_removable(path: Path) -> None:
        """Clear the read-only mark that Git puts on its objects, without which Windows refuses to delete them."""
        if not is_link(path):
            path.chmod(stat.S_IRWXU)

else:
    HELD_FILE_PAUSES_S: tuple[float, ...] = ()

    def long_form(path: Path) -> Path:
        return path

    def is_link(path: Path) -> bool:
        return path.is_symlink()

    def walk(root: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        return os.walk(root)

    def make_removable(path: Path) -> None:
        """Let the owner change a folder; a file needs nothing more to be deleted here."""
        if path.is_dir() and not path.is_symlink():
            path.chmod(stat.S_IRWXU)


def remove_tree(tree: Path) -> bool:
    """Delete a tree, even with folders that forbid it. Returns False when something is still there.

    Where a file is held by a process for a moment, the removal is tried again after each of `HELD_FILE_PAUSES_S`.
    """
    tree = long_form(tree)
    if is_link(tree):
        tree.unlink()
        return True
    shutil.rmtree(tree, ignore_errors=True)
    for pause in (*HELD_FILE_PAUSES_S, None):
        if not tree.exists():
            return True
        for folder, folders, files in walk(tree):
            for path in (Path(folder), *(Path(folder, name) for name in (*folders, *files))):
                _allow_changes(path)
        shutil.rmtree(tree, ignore_errors=True)
        if pause is not None and tree.exists():
            time.sleep(pause)
    return not tree.exists()


def remove_file(path: Path) -> None:
    """Delete a file or a link, also a read-only one; a missing one is fine.

    Raises:
        PermissionError: The folder forbids it, or on Windows somebody holds the file open.
    """
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        _allow_changes(path)
        path.unlink(missing_ok=True)


def _allow_changes(path: Path) -> None:
    try:
        make_removable(path)
    except OSError:
        return  # Someone else's file, or one that just went away; the caller sees what is left.

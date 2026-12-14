"""What working copies do differently on Windows and on POSIX: sharing, measuring, linking and removing files, reading
pipes, and the variables a program needs to start. The only place in `execution` that asks which system runs.

It decides nothing about the pool and holds no state.
"""

import os
import stat
import sys
from pathlib import Path

if sys.platform == "win32":
    import _winapi

    PIPES_CAN_BE_SELECTED = False
    """`select` takes sockets only on Windows."""
    REMOVAL_PAUSES_S: tuple[float, ...] = (0.05, 0.2, 0.5, 1.0, 2.0)
    """A program that just ended, a virus scanner or an indexer can hold a file for a moment."""
    SYSTEM_VARIABLES = (
        *("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "USERNAME", "USERPROFILE"),
        *(
            "HOMEDRIVE",
            "HOMEPATH",
            "APPDATA",
            "LOCALAPPDATA",
            "PROGRAMDATA",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
        ),
    )
    """Without them many programs do not start, Python and Git among them."""
    TEMPORARY_VARIABLES = ("TMPDIR", "TEMP", "TMP")
    GIT_CORE_SETTINGS = "\tlongpaths = true\n"
    """Git for Windows refuses paths longer than 260 characters without it."""
    _EXTENDED = "\\\\?\\"

    def share_content(origin: Path, destination: Path) -> bool:
        """Never shares: Windows has no simple request for it.

        LIMIT: ReFS can clone blocks with FSCTL_DUPLICATE_EXTENTS_TO_FILE; add it when a machine uses Dev Drive.
        """
        return False

    def occupied_bytes(status: os.stat_result) -> int:
        """Windows reports no blocks; the size is the closest it tells without one more call per file."""
        return status.st_size

    def long_form(path: Path) -> Path:
        """Return the form of an absolute path that has no 260-character limit, whatever the registry says."""
        text = str(path)
        if text.startswith(_EXTENDED) or not path.is_absolute():
            return path
        if text.startswith("\\\\"):
            return Path(f"{_EXTENDED}UNC\\{text[2:]}")
        return Path(_EXTENDED + text)

    def is_link(path: Path) -> bool:
        """Tell whether the path is a symbolic link or a junction, without following it."""
        try:
            status = path.lstat()
        except OSError:
            return False
        return stat.S_ISLNK(status.st_mode) or status.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT

    def link_folder(link: Path, target: Path) -> None:
        """Make `link` lead to the folder `target` with a junction: a symbolic link needs a right users lack."""
        _winapi.CreateJunction(str(target), str(link))

    def make_removable(path: Path) -> None:
        """Clear the read-only mark that Git puts on its objects, without which Windows refuses to delete them."""
        if not is_link(path):
            path.chmod(stat.S_IRWXU)

    def flush_to_disk() -> None:
        """Do nothing.

        LIMIT: Windows flushes a whole volume only for an administrator; each record is still written and replaced in one
        step, so a power cut leaves the old one or the new one.
        """

else:
    PIPES_CAN_BE_SELECTED = True
    REMOVAL_PAUSES_S: tuple[float, ...] = ()
    SYSTEM_VARIABLES = ()
    TEMPORARY_VARIABLES = ("TMPDIR",)
    GIT_CORE_SETTINGS = ""
    _FICLONE = 0x40049409
    """Linux request that makes a file share the content of another until one of them changes."""

    def share_content(origin: Path, destination: Path) -> bool:
        """Create `destination` with the content of `origin` shared on disk. Returns False when the file system cannot."""
        if sys.platform != "linux":
            return False
        import fcntl

        with origin.open("rb") as source, destination.open("wb") as target:
            try:
                fcntl.ioctl(target, _FICLONE, source.fileno())
            except OSError:
                return False
        return True

    def occupied_bytes(status: os.stat_result) -> int:
        """Return what a file takes on disk, counting content it shares as its own."""
        return status.st_blocks * 512

    def long_form(path: Path) -> Path:
        return path

    def is_link(path: Path) -> bool:
        return path.is_symlink()

    def link_folder(link: Path, target: Path) -> None:
        link.symlink_to(target, target_is_directory=True)

    def make_removable(path: Path) -> None:
        """Let the owner change a folder; a file needs nothing more to be deleted here."""
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o700)

    def flush_to_disk() -> None:
        os.sync()

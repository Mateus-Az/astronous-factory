"""What working copies do differently on Windows and on POSIX: sharing, measuring and linking files, reading pipes, and
the variables and Git settings they need. The only place in `execution` that asks which system runs.

It decides nothing about the pool and holds no state.
"""

import os
import stat
import sys
from pathlib import Path

if sys.platform == "win32":
    import _winapi
    import ctypes
    import struct
    from ctypes import wintypes

    from astronous.common.commands import PERSON_VARIABLES
    from astronous.common.commands import SYSTEM_VARIABLES as ALL_SYSTEM_VARIABLES
    from astronous.common.programs import run_captured
    from astronous.common.trees import EXTENDED, EXTENDED_SHARE, is_junction

    PIPES_CAN_BE_SELECTED = False
    """`select` takes sockets only on Windows."""
    COPYTREE_KEEPS_LINKS = False
    """It copies what a junction leads to, and guesses the kind of a symbolic link from a target that may be gone."""
    TEMPORARY_VARIABLES: tuple[str, ...] = ("TMPDIR", "TEMP", "TMP")
    SYSTEM_VARIABLES: tuple[str, ...] = tuple(
        name for name in (*ALL_SYSTEM_VARIABLES, *PERSON_VARIABLES) if name not in TEMPORARY_VARIABLES
    )
    """Without them many programs do not start, Python and Git among them."""
    GIT_CORE_SETTINGS: dict[str, str] = {"longpaths": "true", "autocrlf": "false"}
    """Git for Windows refuses paths longer than 260 characters, and its installer turns on another end of line."""
    GIT_REF_OPTIONS = ("--ref-format=reftable",)
    """One file for all branches, because as files two that differ in case, or one called `nul`, stop every fetch."""
    _EVERYBODY = "*S-1-1-0"
    _ACCESS_TIMEOUT_S = 60
    _SET_REPARSE_POINT = 0x900A4
    _OPEN_THE_LINK_ITSELF = 0x02200000
    """FILE_FLAG_BACKUP_SEMANTICS, which folders need, and FILE_FLAG_OPEN_REPARSE_POINT."""
    _control = ctypes.WinDLL("kernel32", use_last_error=True).DeviceIoControl
    _control.argtypes = (
        *(wintypes.HANDLE, wintypes.DWORD, ctypes.c_char_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD),
        *(wintypes.LPDWORD, ctypes.c_void_p),
    )

    def share_content(origin: Path, destination: Path) -> bool:
        """Return False: the caller makes a real copy.

        LIMIT: ReFS can clone blocks with FSCTL_DUPLICATE_EXTENTS_TO_FILE; add it when a machine uses Dev Drive.
        """
        return False

    def occupied_bytes(status: os.stat_result) -> int:
        """Windows reports no blocks; the size is the closest it tells without one more call per file."""
        return status.st_size

    def link_folder(link: Path, target: Path) -> None:
        """Make `link` lead to the folder `target` with a junction: a symbolic link needs a right users lack."""
        _make_junction(link, str(target))

    def make_link(link: Path, target: str, like: os.stat_result) -> None:
        """Make a link of the same kind as the one `like` describes. The target may not exist yet."""
        if is_junction(like):
            _make_junction(link, target)
        else:
            is_folder = bool(like.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
            link.symlink_to(_plain(target), target_is_directory=is_folder)

    def _make_junction(link: Path, target: str) -> None:
        """Write the junction itself: `_winapi.CreateJunction` refuses a target that does not exist yet."""
        shown = os.path.abspath(_plain(target))  # noqa: PTH100 - `resolve` would follow a link
        names = [text.encode("utf-16-le") for text in ("\\??\\" + shown, shown)]
        places = (0, len(names[0]), len(names[0]) + 2, len(names[1]))
        paths = b"".join(name + b"\0\0" for name in names)
        head = struct.pack("<LHHHHHH", stat.IO_REPARSE_TAG_MOUNT_POINT, 8 + len(paths), 0, *places)
        link.mkdir()
        try:
            _set_reparse_point(link, head + paths)
        except BaseException:
            link.rmdir()
            raise

    def _set_reparse_point(folder: Path, content: bytes) -> None:
        access, disposition = _winapi.GENERIC_WRITE, _winapi.OPEN_EXISTING
        handle = _winapi.CreateFile(str(folder), access, 0, 0, disposition, _OPEN_THE_LINK_ITSELF, 0)
        try:
            size = wintypes.DWORD()
            if not _control(
                handle, _SET_REPARSE_POINT, content, len(content), None, 0, ctypes.byref(size), None
            ):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _winapi.CloseHandle(handle)

    def refuse_new_files(folder: Path) -> None:
        """Refuse new files in a folder and below it: there the write permission of a folder stops nothing."""
        _change_access(folder, "/deny", f"{_EVERYBODY}:(CI)(WD,AD)")

    def allow_new_files(folder: Path) -> None:
        _change_access(folder, "/remove:d", _EVERYBODY)

    def _change_access(folder: Path, *change: str) -> None:
        if not folder.is_dir():
            return
        done = run_captured(("icacls", str(folder), *change, "/Q"), _ACCESS_TIMEOUT_S)
        if done.returncode:
            raise OSError(f"cannot change who may write in {folder}: icacls ended with {done.returncode}")

    def _plain(target: str) -> str:
        """Drop the prefix Windows adds to what a link leads to; a junction made with it leads nowhere."""
        if target.startswith(EXTENDED_SHARE):
            return "\\\\" + target.removeprefix(EXTENDED_SHARE)
        return target.removeprefix(EXTENDED)

else:
    PIPES_CAN_BE_SELECTED = True
    COPYTREE_KEEPS_LINKS = True
    TEMPORARY_VARIABLES: tuple[str, ...] = ("TMPDIR",)
    SYSTEM_VARIABLES: tuple[str, ...] = ()
    GIT_CORE_SETTINGS: dict[str, str] = {}
    GIT_REF_OPTIONS = ()
    _FICLONE = 0x40049409
    """Linux request that makes a file share the content of another until one of them changes."""

    def refuse_new_files(folder: Path) -> None:
        """Do nothing: a folder without write permission refuses new files here."""

    def allow_new_files(folder: Path) -> None:
        """Do nothing: write permission is enough here."""

    def share_content(origin: Path, destination: Path) -> bool:
        """Create `destination` with the content of `origin` shared on disk. Returns False when it cannot."""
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

    def link_folder(link: Path, target: Path) -> None:
        link.symlink_to(target, target_is_directory=True)

    def make_link(link: Path, target: str, like: os.stat_result) -> None:
        link.symlink_to(target)

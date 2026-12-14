"""Operating-system differences for the rulebook: opening files without following links and starting scripts."""

import errno
import os
import shlex
import stat
import sys
from collections.abc import Sequence
from pathlib import Path

if sys.platform == "win32":

    def open_plain(path: Path) -> int:
        """Open a regular file without following a symbolic link or reparse point."""
        lstatus = os.lstat(path)
        if stat.S_ISLNK(lstatus.st_mode) or (lstatus.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise OSError(errno.ELOOP, "symbolic link")
        if not stat.S_ISREG(lstatus.st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        descriptor = os.open(path, os.O_RDONLY | os.O_BINARY)
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode):
                raise OSError(errno.EINVAL, "not a regular file")
            if lstatus.st_ino and (status.st_dev, status.st_ino) != (lstatus.st_dev, lstatus.st_ino):
                raise OSError(errno.ELOOP, "symbolic link")
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    def script_command(script: Path, arguments: Sequence[str]) -> list[str]:
        """Return the argument list to run a skill script on Windows."""
        if script.suffix.lower() == ".py":
            return [sys.executable, str(script), *arguments]
        return [str(script), *arguments]

    def split_command(text: str) -> list[str]:
        """Split an editor command without dropping Windows path backslashes."""
        parts = shlex.split(text, posix=False)
        return [part[1:-1] if len(part) >= 2 and part[0] == part[-1] == '"' else part for part in parts]

else:

    def open_plain(path: Path) -> int:
        """Open a file without following a symbolic link and without blocking on a named pipe."""
        # Without O_NONBLOCK a named pipe would stop the reader forever.
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)

    def script_command(script: Path, arguments: Sequence[str]) -> list[str]:
        """Return the argument list to run a skill script."""
        return [str(script), *arguments]

    def split_command(text: str) -> list[str]:
        """Split an editor command as a POSIX shell would."""
        return shlex.split(text)

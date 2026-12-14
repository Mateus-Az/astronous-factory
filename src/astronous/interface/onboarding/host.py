"""What onboarding asks of the computer it runs on. A port, so every check can be tested with a made-up machine."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Protocol

VERSION_TIMEOUT_SECONDS = 5
VERSION_OUTPUT_BYTES = 400


class Host(Protocol):
    def python_version(self) -> tuple[int, int, int]: ...
    def which(self, program: str) -> str | None: ...
    def version_output(self, argv: tuple[str, ...]) -> str | None: ...
    def free_bytes(self, path: Path) -> int | None: ...
    def cpu_count(self) -> int: ...
    def memory_bytes(self) -> int | None: ...
    def port_is_free(self, port: int) -> bool: ...
    def clock_skew_seconds(self, directory: Path) -> float | None: ...
    def mode(self, path: Path) -> int | None: ...
    def is_writable_folder(self, path: Path) -> bool: ...
    def has_entries(self, path: Path) -> bool | None: ...


class RealHost:
    def python_version(self) -> tuple[int, int, int]:
        info = sys.version_info
        return info.major, info.minor, info.micro

    def which(self, program: str) -> str | None:
        return shutil.which(program)

    def version_output(self, argv: tuple[str, ...]) -> str | None:
        try:
            done = subprocess.run(  # noqa: S603 - a fixed argument list, no shell
                argv,
                capture_output=True,
                timeout=VERSION_TIMEOUT_SECONDS,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout[:VERSION_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()

    def free_bytes(self, path: Path) -> int | None:
        try:
            return shutil.disk_usage(_existing_parent(path)).free
        except OSError:
            return None

    def cpu_count(self) -> int:
        return os.cpu_count() or 1

    def memory_bytes(self) -> int | None:
        try:
            return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        except (ValueError, OSError, AttributeError):
            return None

    def port_is_free(self, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                return False
        return True

    def clock_skew_seconds(self, directory: Path) -> float | None:
        try:
            with tempfile.NamedTemporaryFile(dir=_existing_parent(directory)) as stream:
                return abs(time.time() - os.fstat(stream.fileno()).st_mtime)
        except OSError:
            return None

    def mode(self, path: Path) -> int | None:
        try:
            return path.stat().st_mode & 0o777
        except OSError:
            return None

    def is_writable_folder(self, path: Path) -> bool:
        return path.is_dir() and os.access(path, os.W_OK | os.X_OK)

    def has_entries(self, path: Path) -> bool | None:
        if not path.is_dir():
            return None
        try:
            with os.scandir(path) as entries:
                return next(entries, None) is not None
        except OSError:
            return None


def _existing_parent(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current

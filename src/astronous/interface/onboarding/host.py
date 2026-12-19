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

from astronous.common.access import remedy_if_exposed
from astronous.common.programs import run_captured
from astronous.interface.onboarding import platform as onboarding_platform
from astronous.interface.onboarding.platform import Platform

VERSION_TIMEOUT_SECONDS = 5
VERSION_OUTPUT_BYTES = 400


class Host(Protocol):
    def platform(self) -> Platform: ...
    def python_version(self) -> tuple[int, int, int]: ...
    def which(self, program: str) -> str | None: ...
    def version_output(self, argv: tuple[str, ...]) -> str | None: ...
    def free_bytes(self, path: Path) -> int | None: ...
    def cpu_count(self) -> int: ...
    def memory_bytes(self) -> int | None: ...
    def port_is_free(self, port: int) -> bool: ...
    def clock_skew_seconds(self, directory: Path) -> float | None: ...
    def mode(self, path: Path) -> int | None: ...
    def remedy_if_exposed(self, path: Path) -> str: ...
    def is_writable_folder(self, path: Path) -> bool: ...
    def has_entries(self, path: Path) -> bool | None: ...


class RealHost:
    def platform(self) -> Platform:
        return onboarding_platform.current()

    def python_version(self) -> tuple[int, int, int]:
        info = sys.version_info
        return info.major, info.minor, info.micro

    def which(self, program: str) -> str | None:
        return onboarding_platform.which(program)

    def version_output(self, argv: tuple[str, ...]) -> str | None:
        try:
            done = run_captured(argv, VERSION_TIMEOUT_SECONDS)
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
        return onboarding_platform.memory_bytes()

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

    def remedy_if_exposed(self, path: Path) -> str:
        """Return the command that hides a secret from other accounts; empty when only its owner can read it."""
        return remedy_if_exposed(path)

    def is_writable_folder(self, path: Path) -> bool:
        # Only a new file tells: `os.access` does not read the access lists of Windows.
        try:
            with tempfile.TemporaryFile(dir=path):
                return True
        except OSError:
            return False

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

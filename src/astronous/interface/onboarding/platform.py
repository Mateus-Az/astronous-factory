"""Platform differences kept at the edge of onboarding: POSIX and Windows.

No other module in onboarding inspects `sys.platform`. Pure logic receives a `Platform` value instead.
"""

import ctypes
import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from astronous.common.commands import SYSTEM_VARIABLES

PlatformName = Literal["posix", "windows"]

POSIX_SAFE_ENV = ("PATH", "LANG", "LC_ALL", "TZ")
WINDOWS_SAFE_ENV = ("PATH", *SYSTEM_VARIABLES)
WINDOWS_EXTENSIONS = (".cmd", ".bat", ".exe", ".com")


@dataclass(frozen=True)
class Platform:
    """OS-specific command hints and behavior for onboarding."""

    name: PlatformName
    git_install_fix: str
    disk_check_tool: str
    date_check_command: str
    clock_sync_fix: str
    port_check_hint: str

    @property
    def is_windows(self) -> bool:
        return self.name == "windows"

    def home_writable_fix(self, home: Path) -> str:
        if self.is_windows:
            return f'grant your user write access to {home} (icacls "{home}" /grant "%USERNAME%":F)'
        return f"run: chmod u+rwx {home}"

    def port_fix(self, port: int) -> str:
        hint = self.port_check_hint.format(port=port)
        return f"stop what listens there ({hint}) or set factory.listen to another port"


POSIX = Platform(
    name="posix",
    git_install_fix="install Git 2.25 or newer (for example: apt install git)",
    disk_check_tool="df",
    date_check_command="date",
    clock_sync_fix="synchronize the clock (for example: timedatectl set-ntp true)",
    port_check_hint="ss -ltnp",
)

WINDOWS = Platform(
    name="windows",
    git_install_fix="install Git for Windows 2.25 or newer (for example: winget install Git.Git)",
    disk_check_tool="Get-PSDrive",
    date_check_command="Get-Date",
    clock_sync_fix="synchronize the clock (for example: w32tm /resync)",
    port_check_hint="netstat -ano | findstr :{port}",
)

IS_WINDOWS = sys.platform == "win32"


def current() -> Platform:
    """Return the platform this process runs on."""
    return WINDOWS if IS_WINDOWS else POSIX


def has_path_separator(name: str) -> bool:
    return "/" in name or "\\" in name


def which(program: str, path: str | None = None, on_windows: bool | None = None) -> str | None:
    """Find `program` on PATH, including `.cmd`/`.bat` shims installed by npm on Windows."""
    found = shutil.which(program, path=path)
    if found is not None:
        return found
    windows = IS_WINDOWS if on_windows is None else on_windows
    if not windows or has_path_separator(program):
        return None
    return _find_windows_shim(program, path)


def _find_windows_shim(program: str, path: str | None) -> str | None:
    search = os.environ.get("PATH", "") if path is None else path
    lower = program.lower()
    if any(lower.endswith(ext) for ext in WINDOWS_EXTENSIONS):
        return None
    for entry in search.split(os.pathsep):
        if not entry:
            continue
        folder = Path(entry)
        for ext in WINDOWS_EXTENSIONS:
            candidate = folder / f"{program}{ext}"
            if candidate.is_file():
                return str(candidate)
    return None


def program_exists(program: str, cwd: Path, env: Mapping[str, str]) -> bool:
    """Return whether `program` exists as a relative/absolute file or on PATH."""
    if has_path_separator(program):
        path = Path(program)
        if not path.is_absolute():
            path = cwd / path
        if not path.is_file():
            return False
        return True if IS_WINDOWS else os.access(path, os.X_OK)
    return which(program, path=env.get("PATH")) is not None


def resolve_executable(program: str, cwd: Path, env: Mapping[str, str]) -> str:
    """Resolve `program` so `CreateProcess` on Windows can run `.cmd`/`.bat` shims and relative scripts."""
    if not IS_WINDOWS:
        return program
    if has_path_separator(program):
        path = Path(program)
        return str(path if path.is_absolute() else (cwd / path).resolve())
    return which(program, path=env.get("PATH")) or program


def safe_environment(environ: Mapping[str, str], home: Path) -> dict[str, str]:
    """Build a minimal environment for running project checks without leaking user tokens."""
    home.mkdir(exist_ok=True)
    keys = WINDOWS_SAFE_ENV if IS_WINDOWS else POSIX_SAFE_ENV
    env = {name: environ[name] for name in keys if name in environ}
    env.update(HOME=str(home), CI="1")
    if IS_WINDOWS:
        env.update(
            USERPROFILE=str(home),
            APPDATA=str(home / "AppData/Roaming"),
            LOCALAPPDATA=str(home / "AppData/Local"),
        )
    return env


def memory_bytes() -> int | None:
    """Return total physical memory in bytes, or None if unavailable."""
    if sys.platform == "win32":
        return _windows_memory_bytes()
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return None


def _windows_memory_bytes() -> int | None:
    class _MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_uint32),
            ("dwMemoryLoad", ctypes.c_uint32),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    kernel32 = getattr(ctypes, "windll", None)
    if kernel32 is None or not kernel32.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.ullTotalPhys)

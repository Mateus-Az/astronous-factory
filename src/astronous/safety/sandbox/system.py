"""Platform edge for the sandbox: job limits, process groups, pipe pumping, and OS capability checks.

All `sys.platform` branches of the sandbox live here so the rest of the package stays platform-neutral.
"""

import os
import socket
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import IO, BinaryIO

from astronous.common.commands import SYSTEM_VARIABLES
from astronous.common.groups import Group
from astronous.safety.sandbox.errors import SandboxError, UnavailableError
from astronous.safety.sandbox.model import Limits, Protection, Stop

IS_WINDOWS = sys.platform == "win32"
SUPPORTS_SCOPE = not IS_WINDOWS
SUPPORTS_UNIX_SOCKETS = hasattr(socket, "AF_UNIX")
BLOCK = 65536
_INHERITED = ("USERNAME", *(name for name in SYSTEM_VARIABLES if name not in ("TEMP", "TMP")))
"""What every Windows program needs of the system. It tells nothing about the person but the name."""


def variable_name(name: str) -> str:
    """Spell a variable or a pattern of its name as it is compared: Windows ignores case."""
    return name.upper() if IS_WINDOWS else name


def windows_backend_problem(name: str) -> str | None:
    """Return why `name` cannot run on Windows, or None when it is supported there."""
    if name == "bubblewrap":
        return "bubblewrap is not available on Windows; use container or plain"
    if "scope" in name or name == "systemd":
        return "systemd scope is not available on Windows; use container or plain"
    return None


def backend_problem(name: str) -> str | None:
    """Return why `name` cannot run on this operating system, or None when it is supported."""
    return windows_backend_problem(name) if IS_WINDOWS else None


def unavailable_hint() -> str:
    if IS_WINDOWS:
        return "configure `container.image` or lower `minimum` to `plain`"
    return "install bubblewrap or lower `minimum`"


def probe_command(is_container: bool) -> tuple[str, ...]:
    if IS_WINDOWS and not is_container:
        return (sys.executable, "-c", "")
    return ("true",)


def unix_socket() -> socket.socket:
    family: int | None = getattr(socket, "AF_UNIX", None)
    if family is None:
        raise SandboxError("Unix sockets are not supported on this platform")
    return socket.socket(family)


if sys.platform == "win32":
    import ctypes
    import threading
    from ctypes import wintypes

    from astronous.common.trees import is_junction

    PLAIN_PROTECTIONS: frozenset[Protection] = frozenset(
        {Protection.MEMORY, Protection.PROCESSES, Protection.LIFETIME, Protection.CRASH}
    )

    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _JOB_OBJECT_ASSOCIATE_COMPLETION_PORT = 7
    _JOB_OBJECT_EXTENDED_LIMIT_INFO = 9
    _LIMIT_ACTIVE_PROCESS = 0x00000008
    _LIMIT_JOB_MEMORY = 0x00000200
    _LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _MSG_PROCESS_MEMORY_LIMIT = 9
    _MSG_JOB_MEMORY_LIMIT = 10

    class _BasicLimitInfo(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _ExtendedLimitInfo(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimitInfo),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _CompletionPortInfo(ctypes.Structure):
        _fields_ = [
            ("CompletionKey", ctypes.c_void_p),
            ("CompletionPort", wintypes.HANDLE),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateIoCompletionPort.restype = wintypes.HANDLE
    _kernel.CreateIoCompletionPort.argtypes = (
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.c_size_t,
        wintypes.DWORD,
    )
    _kernel.SetInformationJobObject.restype = wintypes.BOOL
    _kernel.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    _kernel.GetQueuedCompletionStatus.restype = wintypes.BOOL
    _kernel.GetQueuedCompletionStatus.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
    )
    _kernel.CloseHandle.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

    def plain_environment(folder: Path, environment: Mapping[str, str]) -> dict[str, str]:
        home, tmp = folder / "home", folder / "tmp"
        settings = {"APPDATA": home / "AppData/Roaming", "LOCALAPPDATA": home / "AppData/Local"}
        for place in (tmp, *settings.values()):
            place.mkdir(parents=True, exist_ok=True)
        folders = {"HOME": home, "USERPROFILE": home, "TMPDIR": tmp, "TEMP": tmp, "TMP": tmp, **settings}
        return {**{name: str(place) for name, place in folders.items()}, **environment}

    def base_environment(environment: Mapping[str, str]) -> dict[str, str]:
        extra = {
            name: os.environ[name] for name in _INHERITED if name in os.environ and name not in environment
        }
        return {**extra, **environment}

    def user_ids() -> tuple[int, int]:
        raise UnavailableError("bubblewrap is not available on Windows; use container or plain")

    def container_user_args(is_podman: bool) -> list[str]:
        return []

    def container_path(path: Path) -> str:
        if path.drive:
            return "/" + path.drive[0].lower() + path.as_posix()[2:]
        return path.as_posix()

    def entry_stat(entry: os.DirEntry[str]) -> os.stat_result:
        return os.lstat(entry.path)

    def entry_size(status: os.stat_result) -> int:
        return status.st_size

    def is_folder(status: os.stat_result) -> bool:
        """Tell a folder from a junction, which npm makes and which may lead back to a folder above."""
        return stat.S_ISDIR(status.st_mode) and not is_junction(status)

    def has_ended(process: Group) -> bool:
        return process.poll() is not None

    def end_group(process: Group) -> None:
        process.end_now()
        process.wait()

    class JobWatch:
        """Applies memory and process limits to a Windows job object and watches for memory violations."""

        def __init__(self, process: Group, limits: Limits | None) -> None:
            self._port: int | None = None
            self._memory_exceeded = False
            job: int | None = getattr(process, "_job", None)
            if not job:
                return
            info = _ExtendedLimitInfo()
            flags = _LIMIT_KILL_ON_JOB_CLOSE
            if limits is not None:
                port = _kernel.CreateIoCompletionPort(_INVALID_HANDLE_VALUE, None, 0, 0)
                if not port:
                    raise SandboxError(
                        f"cannot create completion port: {ctypes.WinError(ctypes.get_last_error())}"
                    )
                self._port = int(port)
                association = _CompletionPortInfo(None, port)
                if not _kernel.SetInformationJobObject(
                    job,
                    _JOB_OBJECT_ASSOCIATE_COMPLETION_PORT,
                    ctypes.byref(association),
                    ctypes.sizeof(association),
                ):
                    error = ctypes.WinError(ctypes.get_last_error())
                    self.close()
                    raise SandboxError(f"cannot watch job limits: {error}") from error
                flags |= _LIMIT_JOB_MEMORY | _LIMIT_ACTIVE_PROCESS
                info.JobMemoryLimit = limits.memory
                info.BasicLimitInformation.ActiveProcessLimit = limits.processes
            info.BasicLimitInformation.LimitFlags = flags
            if not _kernel.SetInformationJobObject(
                job, _JOB_OBJECT_EXTENDED_LIMIT_INFO, ctypes.byref(info), ctypes.sizeof(info)
            ):
                error = ctypes.WinError(ctypes.get_last_error())
                self.close()
                raise SandboxError(f"cannot set job limits: {error}") from error

        def exceeded(self) -> Stop | None:
            if self._port is not None:
                message = wintypes.DWORD(0)
                key = ctypes.c_size_t(0)
                overlapped = ctypes.c_void_p(0)
                while _kernel.GetQueuedCompletionStatus(
                    self._port, ctypes.byref(message), ctypes.byref(key), ctypes.byref(overlapped), 0
                ):
                    if message.value in (_MSG_PROCESS_MEMORY_LIMIT, _MSG_JOB_MEMORY_LIMIT):
                        self._memory_exceeded = True
            return Stop.MEMORY if self._memory_exceeded else None

        def close(self) -> None:
            port, self._port = self._port, None
            if port:
                _kernel.CloseHandle(port)

    class Pump:
        """Copies the pipes of a process to their sinks using reader threads (Windows cannot select pipes)."""

        def __init__(self, streams: dict[IO[bytes], BinaryIO], limit: int) -> None:
            self._lock = threading.Lock()
            self._done = threading.Event()
            self._remaining = len(streams)
            self._threads: list[threading.Thread] = []
            self.dropped = 0
            self._failure: OSError | None = None
            if not streams:
                self._done.set()
            for source, sink in streams.items():
                thread = threading.Thread(target=self._copy, args=(source.fileno(), sink, limit), daemon=True)
                thread.start()
                self._threads.append(thread)

        @property
        def is_open(self) -> bool:
            return not self._done.is_set()

        def move(self, seconds: float) -> None:
            """Wait a moment.

            Raises:
                OSError: Nobody reads a copy any more. The command would wait for ever on its full pipe.
            """
            self._done.wait(min(seconds, 0.05))
            if self._failure:
                raise self._failure

        def close(self) -> None:
            for thread in self._threads:
                thread.join(timeout=1.0)

        def _copy(self, fd: int, sink: BinaryIO, limit: int) -> None:
            left = limit
            try:
                while True:
                    try:
                        block = os.read(fd, BLOCK)
                    except OSError:
                        break
                    if not block:
                        break
                    kept = block[:left]
                    left -= len(kept)
                    dropped = len(block) - len(kept)
                    if dropped:
                        with self._lock:
                            self.dropped += dropped
                    if kept:
                        sink.write(kept)
                        sink.flush()
            except OSError as error:
                self._failure = error
            finally:
                with self._lock:
                    self._remaining -= 1
                    if self._remaining <= 0:
                        self._done.set()

else:
    import selectors

    PLAIN_PROTECTIONS: frozenset[Protection] = frozenset()

    def plain_environment(folder: Path, environment: Mapping[str, str]) -> dict[str, str]:
        folders = {"HOME": str(folder / "home"), "TMPDIR": str(folder / "tmp")}
        for path in folders.values():
            Path(path).mkdir(exist_ok=True)
        return {**folders, **environment}

    def base_environment(environment: Mapping[str, str]) -> dict[str, str]:
        return dict(environment)

    def user_ids() -> tuple[int, int]:
        return os.getuid(), os.getgid()

    def container_user_args(is_podman: bool) -> list[str]:
        args = [f"--user={os.getuid()}:{os.getgid()}"]
        if is_podman:
            args.append("--userns=keep-id")
        return args

    def container_path(path: Path) -> str:
        return str(path)

    def entry_stat(entry: os.DirEntry[str]) -> os.stat_result:
        return entry.stat(follow_symlinks=False)

    def entry_size(status: os.stat_result) -> int:
        return status.st_blocks * 512

    def is_folder(status: os.stat_result) -> bool:
        return stat.S_ISDIR(status.st_mode)

    def has_ended(process: Group) -> bool:
        """Look without reaping: the number of a reaped process can name the group of a stranger."""
        if process.returncode is not None:
            return True
        return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None

    def end_group(process: Group) -> None:
        """End the process and what is left of its group."""
        if process.returncode is None:
            process.end_now()
            process.wait()

    class JobWatch:
        """No-op on POSIX: limits are enforced by systemd scopes or containers."""

        def __init__(self, process: Group, limits: Limits | None) -> None:
            pass

        def exceeded(self) -> Stop | None:
            return None

        def close(self) -> None:
            pass

    class Pump:
        """Copies the pipes of a process to their sinks. Past the limit it keeps reading, so the process never blocks."""

        def __init__(self, streams: dict[IO[bytes], BinaryIO], limit: int) -> None:
            self._selector = selectors.DefaultSelector()
            self._left = {}
            self.dropped = 0
            for source, sink in streams.items():
                self._selector.register(source, selectors.EVENT_READ, sink)
                self._left[source.fileno()] = limit

        @property
        def is_open(self) -> bool:
            return bool(self._selector.get_map())

        def move(self, seconds: float) -> None:
            for key, _ in self._selector.select(seconds):
                block = os.read(key.fd, BLOCK)
                if not block:
                    self._selector.unregister(key.fileobj)
                    continue
                kept = block[: self._left[key.fd]]
                self._left[key.fd] -= len(kept)
                self.dropped += len(block) - len(kept)
                if kept:
                    key.data.write(kept)
                    key.data.flush()

        def close(self) -> None:
            self._selector.close()

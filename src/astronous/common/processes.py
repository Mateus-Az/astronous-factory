"""Process identity, boot time, sleep-counting clock and wake handles, on POSIX and on Windows.

Signals nothing by itself unless asked to end a process or a Windows job object.
"""

import sys

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _PROCESS_TERMINATE = 0x0001
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _SYNCHRONIZE = 0x00100000
    _JOB_OBJECT_TERMINATE = 0x0008
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102
    _WAIT_FAILED = 0xFFFFFFFF
    _MAX_WAIT_MS = 0x7FFFFFFF
    _SYSTEM_TIMEOFDAY_INFORMATION = 3
    _JOB_LIMITS = 9
    _KILL_ON_JOB_CLOSE = 0x2000
    _KILLED_EXIT_CODE = 137

    class _FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class _TimeOfDay(ctypes.Structure):
        _fields_ = [
            ("boot_time", ctypes.c_int64),
            ("current_time", ctypes.c_int64),
            ("timezone_bias", ctypes.c_int64),
            ("timezone_id", wintypes.ULONG),
            ("reserved", wintypes.ULONG),
            ("boot_time_bias", ctypes.c_int64),
            ("sleep_time_bias", ctypes.c_uint64),
        ]

    class _BasicLimit(ctypes.Structure):
        _fields_ = [
            ("per_process_user_time_limit", ctypes.c_int64),
            ("per_job_user_time_limit", ctypes.c_int64),
            ("limit_flags", wintypes.DWORD),
            ("minimum_working_set_size", ctypes.c_size_t),
            ("maximum_working_set_size", ctypes.c_size_t),
            ("active_process_limit", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("priority_class", wintypes.DWORD),
            ("scheduling_class", wintypes.DWORD),
        ]

    class _ExtendedLimit(ctypes.Structure):
        _fields_ = [
            ("basic", _BasicLimit),
            ("io_counters", ctypes.c_uint64 * 6),
            ("process_memory_limit", ctypes.c_size_t),
            ("job_memory_limit", ctypes.c_size_t),
            ("peak_process_memory_used", ctypes.c_size_t),
            ("peak_job_memory_used", ctypes.c_size_t),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.GetTickCount64.restype = ctypes.c_uint64
    _kernel.GetTickCount64.argtypes = ()
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel.GetProcessTimes.restype = wintypes.BOOL
    _kernel.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    )
    _kernel.CreateEventW.restype = wintypes.HANDLE
    _kernel.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel.SetEvent.restype = wintypes.BOOL
    _kernel.SetEvent.argtypes = (wintypes.HANDLE,)
    _kernel.WaitForSingleObject.restype = wintypes.DWORD
    _kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel.WaitForMultipleObjects.restype = wintypes.DWORD
    _kernel.WaitForMultipleObjects.argtypes = (
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.BOOL,
        wintypes.DWORD,
    )
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel.SetInformationJobObject.restype = wintypes.BOOL
    _kernel.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    _kernel.OpenJobObjectW.restype = wintypes.HANDLE
    _kernel.OpenJobObjectW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel.TerminateJobObject.restype = wintypes.BOOL
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.TerminateProcess.restype = wintypes.BOOL
    _kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.CloseHandle.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtQuerySystemInformation.restype = ctypes.c_long
    _ntdll.NtQuerySystemInformation.argtypes = (
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
        ctypes.POINTER(wintypes.ULONG),
    )

    def boot_id() -> str:
        """Return a stable string for this boot of the machine."""
        info = _TimeOfDay()
        status = int(
            _ntdll.NtQuerySystemInformation(
                _SYSTEM_TIMEOFDAY_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), None
            )
        )
        if status != 0:
            raise OSError(f"NtQuerySystemInformation failed with status {status:#x}")
        # Windows moves both by the same amount when somebody sets the clock.
        return str(info.boot_time - info.boot_time_bias)

    def boot_clock() -> float:
        """Seconds since this machine started, sleep included; only differences mean anything."""
        return float(_kernel.GetTickCount64()) / 1000.0

    def start_time(pid: int) -> str:
        """Return a start-time token for living process `pid`, or empty when it does not exist or ended."""
        raw = _kernel.OpenProcess(_SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not raw:
            return ""
        handle = int(raw)
        try:
            if int(_kernel.WaitForSingleObject(handle, 0)) != _WAIT_TIMEOUT:
                return ""
            creation, exited, kernel, user = _FileTime(), _FileTime(), _FileTime(), _FileTime()
            if not _kernel.GetProcessTimes(
                handle, ctypes.byref(creation), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return ""
            return str((int(creation.high) << 32) | int(creation.low))
        finally:
            _kernel.CloseHandle(handle)

    def create_wake() -> int:
        """Create a manual-reset event handle that wakes a process wait."""
        raw = _kernel.CreateEventW(None, True, False, None)
        if not raw:
            raise ctypes.WinError(ctypes.get_last_error())
        return int(raw)

    def signal_wake(handle: int) -> None:
        _kernel.SetEvent(handle)

    def close_wake(handle: int) -> None:
        _kernel.CloseHandle(handle)

    def open_process(pid: int) -> int | None:
        """Open a waitable and terminable handle to `pid`, or None if it is already gone."""
        raw = _kernel.OpenProcess(_SYNCHRONIZE | _PROCESS_TERMINATE, False, pid)
        return int(raw) if raw else None

    def wait_process(handle: int, seconds: float, wake: int | None = None) -> bool:
        """Wait until process `handle` exits, at most `seconds`, ending early when `wake` is signaled."""
        timeout_ms = int(min(max(0.0, seconds) * 1000.0, _MAX_WAIT_MS))
        handles = (wintypes.HANDLE * (2 if wake is not None else 1))(
            *((handle, wake) if wake is not None else (handle,))
        )
        result = int(_kernel.WaitForMultipleObjects(len(handles), handles, False, timeout_ms))
        if result == _WAIT_OBJECT_0:
            return True
        if result == _WAIT_OBJECT_0 + 1:
            return int(_kernel.WaitForSingleObject(handle, 0)) == _WAIT_OBJECT_0
        if result == _WAIT_TIMEOUT:
            return False
        raise ctypes.WinError(ctypes.get_last_error())

    def close_process(handle: int) -> None:
        _kernel.CloseHandle(handle)

    def create_job(name: str | None = None) -> int:
        """Create a job object. Its programs end with it, also when the process that holds it is killed."""
        raw = _kernel.CreateJobObjectW(None, name)
        if not raw:
            raise ctypes.WinError(ctypes.get_last_error())
        limit = _ExtendedLimit()
        limit.basic.limit_flags = _KILL_ON_JOB_CLOSE
        if not _kernel.SetInformationJobObject(raw, _JOB_LIMITS, ctypes.byref(limit), ctypes.sizeof(limit)):
            error = ctypes.WinError(ctypes.get_last_error())
            _kernel.CloseHandle(raw)
            raise error
        return int(raw)

    def terminate_job(name: str) -> None:
        """End every process in the named Windows job object; nothing happens when it is gone."""
        raw = _kernel.OpenJobObjectW(_JOB_OBJECT_TERMINATE, False, name)
        if not raw:
            return
        handle = int(raw)
        try:
            _kernel.TerminateJobObject(handle, _KILLED_EXIT_CODE)
        finally:
            _kernel.CloseHandle(handle)

    def terminate_process(handle: int) -> None:
        """End the process identified by `handle`; nothing happens when it already ended."""
        _kernel.TerminateProcess(handle, _KILLED_EXIT_CODE)

    def kill_pid(pid: int) -> None:
        """End process `pid` immediately; nothing happens when it is already gone."""
        handle = open_process(pid)
        if handle is None:
            return
        try:
            terminate_process(handle)
        finally:
            close_process(handle)

else:
    import os
    import select
    import signal
    import time
    from contextlib import suppress
    from pathlib import Path

    _PROCESSES = Path("/proc")
    _BOOT_ID = _PROCESSES / "sys/kernel/random/boot_id"
    _START_TIME_FIELD = 19
    _DEAD = "ZX"

    def boot_id() -> str:
        """Return a stable string for this boot of the machine."""
        return _BOOT_ID.read_text(encoding="ascii").strip()

    def boot_clock() -> float:
        """Seconds since this machine started, sleep included; only differences mean anything."""
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    def start_time(pid: int) -> str:
        """Return a start-time token for living process `pid`, or empty when it does not exist or ended."""
        try:
            text = (_PROCESSES / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        fields = text.rpartition(")")[2].split()
        if len(fields) <= _START_TIME_FIELD or fields[0] in _DEAD:
            return ""
        return fields[_START_TIME_FIELD]

    def create_wake() -> int:
        """Create an eventfd that wakes a process wait."""
        return os.eventfd(0, os.EFD_CLOEXEC)

    def signal_wake(handle: int) -> None:
        os.eventfd_write(handle, 1)

    def close_wake(handle: int) -> None:
        os.close(handle)

    def open_process(pid: int) -> int | None:
        """Open a pidfd for `pid`, or None if it is already gone."""
        try:
            return os.pidfd_open(pid)
        except ProcessLookupError:
            return None

    def wait_process(handle: int, seconds: float, wake: int | None = None) -> bool:
        """Wait until process `handle` exits, at most `seconds`, ending early when `wake` is readable."""
        poll = select.poll()
        for descriptor in (handle, wake):
            if descriptor is not None:
                poll.register(descriptor, select.POLLIN)
        return handle in dict(poll.poll(max(0.0, seconds) * 1000))

    def close_process(handle: int) -> None:
        os.close(handle)

    def terminate_job(name: str) -> None:
        """Not used on POSIX; groups are signaled by process group id."""

    def terminate_process(handle: int) -> None:
        """Not used on POSIX."""

    def kill_pid(pid: int) -> None:
        """End process group of `pid` immediately; nothing happens when it is already gone."""
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(os.getpgid(pid), signal.SIGKILL)

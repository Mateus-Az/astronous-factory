"""Windows process inspection and termination via ctypes.

Reads running processes (pid, parent, start time, memory, user, working directory and command line)
without external tools or third-party packages. Decides nothing.
"""

import shutil
import sys

from astronous.common.errors import AdapterError

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _TH32CS_SNAPPROCESS = 0x00000002
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_VM_READ = 0x0010
    _PROCESS_QUERY_INFORMATION = 0x0400
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _SYNCHRONIZE = 0x00100000
    _WAIT_TIMEOUT = 0x00000102
    _TOKEN_QUERY = 0x0008
    _TOKEN_USER = 1
    _PROCESS_BASIC_INFORMATION_CLASS = 0
    _ERROR_INVALID_PARAMETER = 87
    _MAX_PATH = 260
    _FILETIME_EPOCH_DIFF = 11644473600
    _TICKS_PER_SECOND = 10_000_000.0
    _KILLED_EXIT_CODE = 137

    _IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8
    _PEB_PARAMETERS_OFFSET = 0x20 if _IS_64BIT else 0x10
    _PARAMS_CWD_OFFSET = 0x38 if _IS_64BIT else 0x24
    _PARAMS_CMDLINE_OFFSET = 0x70 if _IS_64BIT else 0x40
    _MAX_PEB_STRING_BYTES = 65534

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * _MAX_PATH),
        ]

    class _ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    class _ProcessBasicInformation(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_size_t),
            ("Reserved3", ctypes.c_void_p),
        ]

    class _UnicodeString(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [
            ("Sid", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
        ]

    class _TokenUser(ctypes.Structure):
        _fields_ = [("User", _SidAndAttributes)]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll", use_last_error=True)

    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    _kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    _kernel32.K32GetProcessMemoryInfo.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(_ProcessMemoryCounters),
        wintypes.DWORD,
    )
    _kernel32.ReadProcessMemory.restype = wintypes.BOOL
    _kernel32.ReadProcessMemory.argtypes = (
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    )
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)

    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    _advapi32.LookupAccountSidW.restype = wintypes.BOOL
    _advapi32.LookupAccountSidW.argtypes = (
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    )

    _ntdll.NtQueryInformationProcess.restype = wintypes.LONG
    _ntdll.NtQueryInformationProcess.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )

    def _is_alive(handle: int) -> bool:
        return bool(_kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT)

    def _handle_start_time(handle: int) -> float | None:
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel_time = wintypes.FILETIME()
        user_time = wintypes.FILETIME()
        if not _kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            return None
        ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        return ticks / _TICKS_PER_SECOND - _FILETIME_EPOCH_DIFF if ticks else None

    def _process_memory(handle: int) -> int:
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if _kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return int(counters.WorkingSetSize)
        return 0

    def _process_user(handle: int) -> str:
        token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(handle, _TOKEN_QUERY, ctypes.byref(token)):
            return ""
        try:
            return _token_user_name(token.value or 0)
        finally:
            _kernel32.CloseHandle(token)

    def _token_user_name(token: int) -> str:
        needed = wintypes.DWORD(0)
        _advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(needed))
        if not needed.value:
            return ""
        buffer = ctypes.create_string_buffer(needed.value)
        if not _advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, needed.value, ctypes.byref(needed)):
            return ""
        sid = _TokenUser.from_buffer(buffer).User.Sid
        name_len = wintypes.DWORD(256)
        domain_len = wintypes.DWORD(256)
        name = ctypes.create_unicode_buffer(name_len.value)
        domain = ctypes.create_unicode_buffer(domain_len.value)
        sid_type = wintypes.DWORD(0)
        if _advapi32.LookupAccountSidW(
            None, sid, name, ctypes.byref(name_len), domain, ctypes.byref(domain_len), ctypes.byref(sid_type)
        ):
            return name.value
        return ""

    def _read_unicode_string(handle: int, address: int) -> str:
        text = _UnicodeString()
        if not _kernel32.ReadProcessMemory(handle, address, ctypes.byref(text), ctypes.sizeof(text), None):
            return ""
        if not text.Length or text.Length > _MAX_PEB_STRING_BYTES or not text.Buffer:
            return ""
        buffer = ctypes.create_string_buffer(text.Length)
        if not _kernel32.ReadProcessMemory(handle, text.Buffer, buffer, text.Length, None):
            return ""
        return buffer.raw.decode("utf-16-le", errors="replace")

    def _read_peb_strings(handle: int) -> tuple[str, str]:
        pbi = _ProcessBasicInformation()
        status = _ntdll.NtQueryInformationProcess(
            handle, _PROCESS_BASIC_INFORMATION_CLASS, ctypes.byref(pbi), ctypes.sizeof(pbi), None
        )
        if status != 0 or not pbi.PebBaseAddress:
            return "", ""
        params = ctypes.c_void_p()
        peb_address = int(pbi.PebBaseAddress)
        if not _kernel32.ReadProcessMemory(
            handle, peb_address + _PEB_PARAMETERS_OFFSET, ctypes.byref(params), ctypes.sizeof(params), None
        ):
            return "", ""
        if not params.value:
            return "", ""
        params_address = int(params.value)
        cwd = _read_unicode_string(handle, params_address + _PARAMS_CWD_OFFSET)
        if len(cwd) > 3 and cwd.endswith("\\"):
            cwd = cwd.rstrip("\\")
        command = _read_unicode_string(handle, params_address + _PARAMS_CMDLINE_OFFSET)
        return cwd, command

    def _image_path(handle: int) -> str:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return ""

    def _snapshot_entries() -> list[tuple[int, int, str]]:
        snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if snapshot == _INVALID_HANDLE_VALUE:
            raise AdapterError(f"local: could not snapshot processes (error {ctypes.get_last_error()})")
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            found: list[tuple[int, int, str]] = []
            if _kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    found.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile))
                    if not _kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                        break
            return found
        finally:
            _kernel32.CloseHandle(snapshot)

    def _inspect_process(
        pid: int, ppid: int, exe: str
    ) -> tuple[int, int, int, float, int, str, str, str] | None:
        if pid == 0:
            return None
        full = True
        handle = _kernel32.OpenProcess(
            _PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ | _SYNCHRONIZE, False, pid
        )
        if not handle:
            full = False
            handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if not handle:
            return None
        try:
            if not _is_alive(handle):
                return None
            started_at = _handle_start_time(handle)
            if started_at is None:
                return None
            cwd, command = _read_peb_strings(handle) if full else ("", "")
            if not command:
                command = _image_path(handle) or exe
            return (
                pid,
                pid,
                ppid,
                started_at,
                _process_memory(handle),
                _process_user(handle),
                cwd,
                command.strip(),
            )
        finally:
            _kernel32.CloseHandle(handle)

    def list_raw_processes() -> list[tuple[int, int, int, float, int, str, str, str]]:
        """Return (pid, pgid, ppid, started_at, memory_bytes, user, cwd, command) for reachable processes."""
        rows = []
        for pid, ppid, exe in _snapshot_entries():
            inspected = _inspect_process(pid, ppid, exe)
            if inspected is not None:
                rows.append(inspected)
        return rows

    def local_start_time(pid: int) -> float | None:
        """Return when a process of this machine started (epoch seconds), or None when it is not running."""
        if pid <= 0:
            return None
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid)
        if not handle:
            return None
        try:
            return _handle_start_time(handle) if _is_alive(handle) else None
        finally:
            _kernel32.CloseHandle(handle)

    def terminate_receiver(receiver: str) -> None:
        """End the target process on this machine. Raises `AdapterError` when Windows refuses."""
        pid = abs(int(receiver))
        handle = _kernel32.OpenProcess(_PROCESS_TERMINATE | _SYNCHRONIZE, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == _ERROR_INVALID_PARAMETER:
                return
            raise AdapterError(f"local: could not open process {pid} to terminate (error {error})")
        try:
            if not _is_alive(handle):
                return
            if not _kernel32.TerminateProcess(handle, _KILLED_EXIT_CODE) and _is_alive(handle):
                raise AdapterError(
                    f"local: could not terminate process {pid} (error {ctypes.get_last_error()})"
                )
        finally:
            _kernel32.CloseHandle(handle)

    def remove_folder(folder: str) -> None:
        """Remove a folder on this machine. Raises `AdapterError` when removal fails."""
        try:
            shutil.rmtree(folder)
        except FileNotFoundError:
            return
        except OSError as error:
            raise AdapterError(f"local: could not remove {folder}: {error}") from error

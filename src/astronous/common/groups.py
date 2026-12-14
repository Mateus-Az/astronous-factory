"""Starts a program together with whatever it starts later, so that all of it can be ended, on POSIX and on Windows."""

import subprocess
import sys
from collections.abc import Sequence
from typing import Any

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _CREATE_SUSPENDED = 0x4
    _KILLED_EXIT_CODE = 137
    """What a shell reports for a killed program; the job object needs some number."""
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _resume_process = ctypes.WinDLL("ntdll").NtResumeProcess
    _resume_process.argtypes = (wintypes.HANDLE,)

    class Group(subprocess.Popen[bytes]):
        """A started program and its descendants, held by a job object."""

        def __init__(self, argv: Sequence[str], **options: Any) -> None:
            self._job: int | None = _kernel.CreateJobObjectW(None, None)
            if not self._job:
                raise ctypes.WinError(ctypes.get_last_error())
            # Suspended until it is in the job: a child started before that would be out of reach.
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED
            try:
                super().__init__(list(argv), creationflags=flags, **options)
            except BaseException:
                self._close_job()
                raise
            handle = int(self._handle)  # type: ignore[attr-defined]
            if not _kernel.AssignProcessToJobObject(self._job, handle):
                error = ctypes.WinError(ctypes.get_last_error())
                self.kill()
                self.wait()
                self._close_job()
                raise error
            _resume_process(handle)

        def ask_to_end(self) -> None:
            """Ask the group to end. Windows has no such request for a program without a window, so this ends it."""
            self.end_now()

        def end_now(self) -> None:
            """End every process of the group; nothing happens when all ended."""
            if self._job:
                _kernel.TerminateJobObject(self._job, _KILLED_EXIT_CODE)

        def _close_job(self) -> None:
            job, self._job = getattr(self, "_job", None), None
            if job:
                _kernel.CloseHandle(job)

        def __del__(self, *arguments: Any) -> None:
            self._close_job()
            super().__del__(*arguments)

else:
    import os
    import signal
    from contextlib import suppress

    class Group(subprocess.Popen[bytes]):
        """A started program and its descendants, in a session of their own."""

        def __init__(self, argv: Sequence[str], **options: Any) -> None:
            super().__init__(list(argv), start_new_session=True, **options)

        def ask_to_end(self) -> None:
            """Ask the group to end; it may take its time, or ignore it."""
            self._signal(signal.SIGTERM)

        def end_now(self) -> None:
            """End every process of the group; nothing happens when all ended."""
            self._signal(signal.SIGKILL)

        def _signal(self, number: signal.Signals) -> None:
            # A group whose members all ended, or ended as another user, has nothing left to stop.
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, number)

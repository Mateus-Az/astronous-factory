"""Windows launch wrapper: holds a named job object, writes begun/identity/exit, and ends leftover children.

Runs alone as `python -I windows_wrapper.py <folder> <job_name> <program> [args...]`, so that the command goes on when the
worker restarts. Besides the standard library it loads only `common`. Does nothing on non-Windows systems.
"""

import os
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    # `-I` leaves only the standard library in reach. This installation goes last, so it hides nothing.
    sys.path.append(str(Path(__file__).resolve().parents[2]))

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    from astronous.common.processes import boot_id, create_job, start_time

    _CREATE_SUSPENDED = 0x00000004
    _KILLED_EXIT_CODE = 137
    _NOT_BEGUN = 125
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel.TerminateJobObject.restype = wintypes.BOOL
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.CloseHandle.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)

    def _write_atomic(path: Path, text: str) -> None:
        temporary = path.with_suffix(".new")
        temporary.write_text(text, encoding="ascii")
        temporary.replace(path)

    def main(argv: list[str]) -> int:
        folder, job_name, command = Path(argv[0]), argv[1], argv[2:]
        try:
            (folder / "begun").mkdir()
        except FileExistsError:
            return _NOT_BEGUN
        job = create_job(job_name)
        try:
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | _CREATE_SUSPENDED
            child = subprocess.Popen(command, stdin=0, stdout=1, stderr=2, creationflags=flags)
            handle = int(child._handle)  # type: ignore[attr-defined]
            if not _kernel.AssignProcessToJobObject(job, handle):
                error = ctypes.WinError(ctypes.get_last_error())
                child.kill()
                child.wait()
                raise error
            _write_atomic(folder / "identity", f"{os.getpid()} {start_time(os.getpid())}\n{boot_id()}\n")
            _ntdll.NtResumeProcess(handle)
            code = child.wait()
            _write_atomic(folder / "exit", f"{code}\n")
            _kernel.TerminateJobObject(job, _KILLED_EXIT_CODE)
            return 0
        except OSError as error:
            sys.stderr.buffer.write(f"{error}\n".encode("utf-8", "replace"))
            sys.stderr.flush()
            return _NOT_BEGUN
        finally:
            _kernel.CloseHandle(job)

else:

    def main(argv: list[str]) -> int:
        del argv
        raise RuntimeError("windows_wrapper is only used on Windows")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

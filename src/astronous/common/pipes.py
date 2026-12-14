"""Waits, with a limit, for what a program writes into a pipe, on POSIX and on Windows."""

import os
import sys
from typing import IO

if sys.platform == "win32":
    import ctypes
    import msvcrt
    import time
    from ctypes import wintypes

    _RETRY_S = 0.01
    _BROKEN_PIPE = 109
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.PeekNamedPipe.argtypes = (
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    )

    def read_within(stream: IO[bytes], seconds: float, size: int) -> bytes | None:
        """Return up to `size` bytes, `b""` when every writer ended, or None when nothing came in `seconds`."""
        # `select` takes only sockets here, so the pipe is asked how much it holds until there is something.
        handle = msvcrt.get_osfhandle(stream.fileno())
        deadline = time.monotonic() + seconds
        held = wintypes.DWORD()
        while _kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(held), None):
            if held.value:
                return os.read(stream.fileno(), min(held.value, size))
            if time.monotonic() >= deadline:
                return None
            time.sleep(_RETRY_S)
        error = ctypes.get_last_error()
        if error != _BROKEN_PIPE:
            raise ctypes.WinError(error)
        return b""

else:
    import selectors

    def read_within(stream: IO[bytes], seconds: float, size: int) -> bytes | None:
        """Return up to `size` bytes, `b""` when every writer ended, or None when nothing came in `seconds`."""
        with selectors.DefaultSelector() as selector:
            selector.register(stream, selectors.EVENT_READ)
            if not selector.select(seconds):
                return None
        return os.read(stream.fileno(), size)

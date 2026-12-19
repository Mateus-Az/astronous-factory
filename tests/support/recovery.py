"""Interrupt one local writer at a time at Python I/O boundaries, without touching the test runner."""

import errno
import io
import os
import signal
import sqlite3
import sys
import tempfile
import traceback
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import FrameType
from typing import Any

from astronous.common.errors import AstronousError

_Action = Callable[[Path], object]
_DISK = {"write", "fsync", "fdatasync", "rename", "replace", "link", "unlink", "sendfile", "copy_file_range"}


def _boundary(call: Any) -> bool:
    name, owner = call.__name__, call.__self__
    if owner is sys.modules[os.name]:
        return name in _DISK
    if isinstance(owner, io.IOBase) and not isinstance(owner, io.StringIO | io.BytesIO):
        return name in {"write", "flush"} or (name == "__exit__" and "r" not in getattr(owner, "mode", "r"))
    if isinstance(owner, sqlite3.Connection):
        return name in {"execute", "executemany", "executescript", "commit"}
    return False


def _interrupt(write: _Action, root: Path, remaining: int) -> None:
    def profile(frame: FrameType, event: str, call: Any) -> None:
        nonlocal remaining
        if event == "c_return" and _boundary(call):
            remaining -= 1
            if remaining == 0:
                os.kill(os.getpid(), signal.SIGKILL)

    sys.setprofile(profile)
    write(root)
    sys.setprofile(None)


def _fail_write(write: _Action, root: Path, remaining: int, code: int) -> bool:
    def profile(frame: FrameType, event: str, call: Any) -> None:
        nonlocal remaining
        if event != "c_call" or not _boundary(call):
            return
        if call.__name__ == "__exit__" or isinstance(call.__self__, sqlite3.Connection):
            return
        remaining -= 1
        if remaining == 0:
            raise OSError(code, os.strerror(code))

    previous = sys.getprofile()
    try:
        sys.setprofile(profile)
        write(root)
    except (OSError, AstronousError):
        if remaining != 0:
            raise
    finally:
        sys.setprofile(previous)
    return remaining == 0


def _disk_errors(write: _Action, restart: _Action, prepare: _Action) -> None:
    for code in (errno.ENOSPC, errno.EROFS):
        for point in range(1, 257):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                prepare(root)
                if not _fail_write(write, root, point, code):
                    break
                try:
                    restart(root)
                except Exception as error:
                    error.add_note(f"after {errno.errorcode[code]} at operation {point}")
                    raise


def _child(work: Callable[[], object]) -> int:
    child = os.fork()
    if child == 0:
        try:
            signal.alarm(10)
            work()
        except BaseException:
            sys.setprofile(None)
            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    return child


def _wait(child: int) -> int:
    return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])


def crash_each(write: _Action, restart: _Action, prepare: _Action = lambda root: None) -> int:
    """Kill after each boundary, then inject full and read-only errors. Return the verified kill count."""
    for point in range(1, 257):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prepare(root)
            child = _child(partial(_interrupt, write, root, point))
            status = _wait(child)
            if status not in (0, -signal.SIGKILL) or (point == 1 and status == 0):
                raise AssertionError(f"expected a writer at boundary {point}, exit status {status}")
            try:
                restart(root)
            except Exception as error:
                error.add_note(f"after boundary {point}, exit status {status}")
                raise
            if status == 0:
                _disk_errors(write, restart, prepare)
                return point - 1
    raise AssertionError("writer did not finish within 256 boundaries")


def together(first: Callable[[], object], second: Callable[[], object]) -> None:
    """Run one competing writer in a child while the caller runs the other."""
    child = _child(first)
    try:
        second()
    finally:
        status = _wait(child)
    if status:
        raise AssertionError(f"competing writer exited with status {status}")

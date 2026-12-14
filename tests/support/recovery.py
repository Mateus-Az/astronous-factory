"""Interrupt one local writer at a time at Python I/O boundaries, without touching the test runner.

The writer runs in a fork of the test. Windows has none, so there a new Python receives the writer as bytes.
"""

import errno
import importlib
import io
import marshal
import os
import pickle
import signal
import sqlite3
import subprocess
import sys
import tempfile
import traceback
import unittest
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import CellType, FrameType, FunctionType, ModuleType
from typing import Any

from astronous.common.errors import AstronousError

_Action = Callable[[Path], object]
_Ended = Callable[[], int]
"""Waits for a started writer and returns its exit status, negative or `_KILLED` when it was killed."""
_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)
"""Windows ends a process at once on either number, without running anything more in it."""
_KILLED = -_KILL if hasattr(os, "fork") else int(_KILL)
_CHILD_LIMIT_S = 60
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
                os.kill(os.getpid(), _KILL)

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


def _run(work: Callable[[], object]) -> None:
    """Run the work and leave the process, so that nothing of the test runner runs after it."""
    try:
        work()
    except BaseException:
        sys.setprofile(None)
        traceback.print_exc()
        os._exit(1)
    os._exit(0)


def _forked(work: Callable[[], object]) -> _Ended:
    child = os.fork()
    if child == 0:
        signal.alarm(10)
        _run(work)
    return lambda: os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])


class _Sent(pickle.Pickler):
    """Also pickles what a test writes inline: lambdas, local functions and the test itself."""

    def reducer_override(self, value: Any) -> Any:
        if isinstance(value, ModuleType):
            return importlib.import_module, (value.__name__,)
        if isinstance(value, unittest.TestCase):
            return type(value), (value._testMethodName,)
        if isinstance(value, FunctionType) and "<" in value.__qualname__:
            cells = tuple(cell.cell_contents for cell in value.__closure__ or ())
            code = marshal.dumps(value.__code__)
            return _function, (code, value.__module__, value.__defaults__, cells)
        return NotImplemented


def _function(code: bytes, module: str, defaults: Any, cells: tuple[Any, ...]) -> FunctionType:
    names = importlib.import_module(module).__dict__
    closure = tuple(CellType(value) for value in cells)
    return FunctionType(marshal.loads(code), names, None, defaults, closure)


def _spawned(work: Callable[[], object]) -> _Ended:
    """Start a new Python on the work, and return once it is loaded and about to run it."""
    payload = io.BytesIO()
    _Sent(payload).dump(work)
    program = "from tests.support import recovery; recovery.receive()"
    child = subprocess.Popen([sys.executable, "-c", program], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert child.stdin and child.stdout
    child.stdin.write(len(payload.getvalue()).to_bytes(8) + payload.getvalue())
    child.stdin.flush()
    ready = child.stdout.readline()
    child.stdin.close()

    def ended() -> int:
        try:
            child.communicate(timeout=_CHILD_LIMIT_S) if ready else child.wait(_CHILD_LIMIT_S)
        finally:
            child.kill()
        return child.returncode

    return ended


def receive() -> None:
    """Load the work from the parent, say so, and run it."""
    size = int.from_bytes(sys.stdin.buffer.read(8))
    work = pickle.loads(sys.stdin.buffer.read(size))
    print("ready", flush=True)
    _run(work)


_child = _forked if hasattr(os, "fork") else _spawned


def crash_each(write: _Action, restart: _Action, prepare: _Action = lambda root: None) -> int:
    """Kill after each boundary, then inject full and read-only errors. Return the verified kill count."""
    for point in range(1, 257):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prepare(root)
            status = _child(partial(_interrupt, write, root, point))()
            if status not in (0, _KILLED) or (point == 1 and status == 0):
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
    ended = _child(first)
    try:
        second()
    finally:
        status = ended()
    if status:
        raise AssertionError(f"competing writer exited with status {status}")

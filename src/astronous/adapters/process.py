"""Starts a command as its own process group, finds it again after a restart, and stops the whole group.

The output goes to files, so the command survives the program that started it. It does not know what the command means.
"""

import os
import select
import shutil
import signal
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.adapters.identity import Identity, is_alive, parse_identity
from astronous.common.errors import AdapterError

# The wrapper is constant and receives the command as arguments, so no text from a job is ever read by a shell.
# `begun` is taken once: by the wrapper before it runs anything, or by `attach` to say it never may.
# The trap keeps it alive through SIGTERM until the command ends; the last line takes what the command left behind.
_WRAPPER = """
trap : TERM INT HUP
mkdir "$0/begun" || exit 125
{ cat /proc/$$/stat /proc/sys/kernel/random/boot_id >"$0/identity.new" && mv "$0/identity.new" "$0/identity"; } || exit 125
"$@"
code=$?
echo "$code" >"$0/exit.new" && mv "$0/exit.new" "$0/exit"
kill -s KILL 0
"""
_IDENTITY_WAIT_S = 10.0
_KILL_WAIT_S = 5.0
STOP_GRACE_S = 15.0
_ERROR_TAIL_BYTES = 1 << 16


@dataclass(frozen=True)
class Launch:
    arguments: tuple[str, ...]
    directory: Path
    environment: Mapping[str, str]
    input: str | None = None
    """Text for the standard input; None leaves it empty."""


class GroupProcess:
    """One command that was started in `folder`, running or ended."""

    def __init__(self, folder: Path, descriptor: int | None, child: "subprocess.Popen[bytes] | None") -> None:
        self.folder = folder
        self._descriptor = descriptor
        self._child = child

    @property
    def output(self) -> Path:
        return self.folder / "output"

    @property
    def is_running(self) -> bool:
        return not self.wait(0)

    def wait(self, seconds: float, wake: int | None = None) -> bool:
        """Wait until the process ends, at most `seconds`. Returns whether it ended.

        Args:
            seconds: The longest wait.
            wake: A file descriptor that ends the wait early when it can be read.
        """
        if self._descriptor is None:
            return True
        poll = select.poll()
        for descriptor in (self._descriptor, wake):
            if descriptor is not None:
                poll.register(descriptor, select.POLLIN)
        if self._descriptor not in dict(poll.poll(max(0.0, seconds) * 1000)):
            return False
        self.close()
        return True

    def close(self) -> None:
        """Release what the system holds for an ended process; a running one goes on, unwatched."""
        if self._descriptor is not None:
            os.close(self._descriptor)
            self._descriptor = None
        if self._child is not None:
            self._child.poll()
            self._child = None

    def exit_code(self) -> int | None:
        """Return what the command answered, or None when it was killed before answering."""
        try:
            return int((self.folder / "exit").read_text(encoding="ascii"))
        except FileNotFoundError:
            return None

    def output_size(self) -> int:
        return sum((self.folder / name).stat().st_size for name in ("output", "error"))

    def error_tail(self) -> str:
        with (self.folder / "error").open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - _ERROR_TAIL_BYTES))
            return stream.read().decode("utf-8", "replace")

    def stop(self, grace_s: float = STOP_GRACE_S) -> None:
        """End the whole group: ask, wait `grace_s`, then kill. Nothing happens when it already ended.

        LIMIT: a child that moved itself to another session is out of reach; a scope or a container as `wrap`,
        or the cleanup module, finds it.

        Raises:
            AdapterError: The group is still there after being killed.
        """
        if not self._signal(signal.SIGTERM) or self.wait(grace_s):
            return
        self._signal(signal.SIGKILL)
        if not self.wait(_KILL_WAIT_S):
            raise AdapterError(f"the process group of {self.folder} does not end; look for blocked storage")

    def _signal(self, number: signal.Signals) -> bool:
        # While the wrapper lives, its number names this group and no other.
        if not self.is_running:
            return False
        os.killpg(_read_identity(self.folder).pid, number)
        return True


def launch(request: Launch, folder: Path) -> GroupProcess:
    """Start a command whose files live in `folder`, which must not exist yet.

    Raises:
        AdapterError: It was launched before, the program does not exist, or the system refused.
    """
    program = _find_program(request)
    try:
        folder.mkdir(parents=True)
    except FileExistsError as error:
        raise AdapterError(f"{folder} exists: this work was launched before; attach to it") from error
    if request.input is not None:
        (folder / "input").write_text(request.input, encoding="utf-8")
    try:
        child = _spawn(request, program, folder)
    except OSError as error:
        raise AdapterError(f"could not start {program}: {error}") from error
    process = GroupProcess(folder, os.pidfd_open(child.pid), child)
    _await_identity(process, child)
    return process


def attach(folder: Path) -> GroupProcess | None:
    """Find what was launched in `folder`; None when its command never began, and then it never will."""
    if not folder.is_dir():
        return None
    try:
        (folder / "begun").mkdir()
        return None
    except FileExistsError:
        pass
    deadline = time.monotonic() + _IDENTITY_WAIT_S
    while not (folder / "identity").exists():
        if time.monotonic() > deadline:
            return None
        time.sleep(0.01)
    return GroupProcess(folder, _open_living(_read_identity(folder)), None)


def _find_program(request: Launch) -> str:
    """Return a path, because `sh` would read a bare name such as `test` as one of its own commands."""
    program = request.arguments[0]
    place = str(request.directory / program) if "/" in program else program
    found = shutil.which(place, path=request.environment.get("PATH"))
    if not found:
        raise AdapterError(f"{program} is not installed on this machine, or not in PATH")
    return str(Path(found).absolute())


def _spawn(request: Launch, program: str, folder: Path) -> "subprocess.Popen[bytes]":
    source = folder / "input" if request.input is not None else Path(os.devnull)
    with (
        source.open("rb") as stdin,
        (folder / "output").open("ab") as stdout,
        (folder / "error").open("ab") as stderr,
    ):
        return subprocess.Popen(
            ["/bin/sh", "-c", _WRAPPER, str(folder), program, *request.arguments[1:]],
            cwd=request.directory,
            env=dict(request.environment),
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )


def _await_identity(process: GroupProcess, child: "subprocess.Popen[bytes]") -> None:
    deadline = time.monotonic() + _IDENTITY_WAIT_S
    while not (process.folder / "identity").exists():
        if time.monotonic() > deadline:
            os.killpg(child.pid, signal.SIGKILL)
        # Look again after it ended: a short command may have begun and finished between the two lines.
        if process.wait(0.002) and not (process.folder / "identity").exists():
            detail = process.error_tail().strip()[-300:]
            raise AdapterError(f"the command did not begin in {process.folder}: {detail or 'no answer'}")


def _read_identity(folder: Path) -> Identity:
    try:
        return parse_identity((folder / "identity").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError, IndexError) as error:
        raise AdapterError(f"{folder / 'identity'} cannot be read: {error}") from error


def _open_living(identity: Identity) -> int | None:
    if not is_alive(identity):
        return None
    try:
        descriptor = os.pidfd_open(identity.pid)
    except ProcessLookupError:
        return None
    if is_alive(identity):
        return descriptor
    os.close(descriptor)
    return None

"""Looks at running processes on this machine or another, and runs the few commands cleanup needs there.

It observes and signals through one `Runner`; it decides nothing.
"""

import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import AdapterError
from astronous.safety.cleanup import _windows

LOCAL = "local"
START_TOLERANCE_SECONDS = 5
"""Two readings of one start time differ by clock rounding, never by more than this."""

_DEAD_STATES = "ZX"

Runner = Callable[[str, Sequence[str]], str]
"""Run a command on a machine and return its output. Raises `AdapterError` when it fails."""

# Output per process: v2|pid|group|ppid|start (epoch of that machine)|memory bytes|user|cwd|command line
# A process chooses its own folder and arguments: a line end or a `|` in them would start a false record or shift a field.
_PROBE = r"""
n=$(date +%s)
ps -eo pid=,pgid=,ppid=,etimes=,rss=,user= | while read -r i g p e r u; do
  c=$(readlink "/proc/$i/cwd" 2>/dev/null) || continue
  c=${c//|/$'\001'}; c=${c//$'\n'/$'\002'}; c=${c//$'\r'/$'\003'}
  a=(); mapfile -d '' -t a 2>/dev/null <"/proc/$i/cmdline"
  w=${a[*]}; w=${w//[$'\n\r']/ }
  printf 'v2|%s|%s|%s|%s|%s|%s|%s|%s\n' "$i" "$g" "$p" "$((n-e))" "$((r*1024))" "$u" "$c" "$w"
done 2>/dev/null
"""
_CWD_CHARACTERS = str.maketrans("\1\2\3", "|\n\r")
_ENCODE_CWD = str.maketrans("|\n\r", "\1\2\3")
_CLEAN_COMMAND = str.maketrans("\n\r", "  ")


@dataclass(frozen=True)
class Process:
    pid: int
    pgid: int
    started_at: float
    user: str
    cwd: str
    command: str
    ppid: int = 0
    memory_bytes: int = 0


def own_group() -> int:
    """Process group of this process on POSIX, or its pid on Windows."""
    if sys.platform == "win32":
        return os.getpid()
    return os.getpgrp()


def _run_local_windows(argv: Sequence[str]) -> str | None:
    if sys.platform != "win32":
        return None
    if list(argv) == ["bash", "-c", _PROBE]:
        return "\n".join(
            f"v2|{pid}|{pgid}|{ppid}|{started_at:.3f}|{memory}|{user}|"
            f"{cwd.translate(_ENCODE_CWD)}|{command.translate(_CLEAN_COMMAND)}"
            for pid, pgid, ppid, started_at, memory, user, cwd, command in _windows.list_raw_processes()
        )
    if argv and argv[0] == "kill" and len(argv) >= 4:
        _windows.terminate_receiver(argv[3])
        return ""
    if argv and argv[0] == "rm" and len(argv) >= 4:
        _windows.remove_folder(argv[3])
        return ""
    return None


def make_runner(remote_command: Sequence[str], timeout_seconds: float = 90) -> Runner:
    """Build a runner: `local` runs the argument list directly, any other name goes through `remote_command`."""

    def run(machine: str, argv: Sequence[str]) -> str:
        if machine == LOCAL:
            handled = _run_local_windows(argv)
            if handled is not None:
                return handled
            command = list(argv)
        else:
            prefix = [part.replace("{machine}", machine) for part in remote_command]
            command = [*prefix, shlex.join(argv)]
        try:
            done = subprocess.run(
                command,
                capture_output=True,
                encoding="utf-8",
                errors="surrogateescape",
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise AdapterError(
                f"{machine}: could not run `{argv[0]}` ({error}); check that it is reachable"
            ) from error
        if done.returncode:
            raise AdapterError(f"{machine}: `{argv[0]}` failed: {done.stderr.strip() or done.returncode}")
        return done.stdout

    return run


def _parse_float(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def _parse_line(line: str) -> Process | None:
    if line.startswith("v2|"):
        fields = line.split("|", 8)
        started = _parse_float(fields[4]) if len(fields) == 9 else None
        if (
            len(fields) == 9
            and started is not None
            and fields[1].isdigit()
            and fields[2].isdigit()
            and fields[3].isdigit()
            and fields[5].isdigit()
        ):
            return Process(
                int(fields[1]),
                int(fields[2]),
                started,
                fields[6],
                fields[7].translate(_CWD_CHARACTERS),
                fields[8].strip(),
                ppid=int(fields[3]),
                memory_bytes=int(fields[5]),
            )
        return None
    fields = line.split("|", 5)
    if len(fields) == 6 and fields[0].isdigit() and fields[1].isdigit() and fields[2].lstrip("-").isdigit():
        return Process(
            int(fields[0]),
            int(fields[1]),
            float(fields[2]),
            fields[3],
            fields[4].translate(_CWD_CHARACTERS),
            fields[5].strip(),
        )
    return None


def list_processes(run: Runner, machine: str) -> list[Process]:
    found = []
    for line in run(machine, ["bash", "-c", _PROBE]).split("\n"):
        process = _parse_line(line)
        if process is not None:
            found.append(process)
    return found


@dataclass(frozen=True)
class _Index:
    by_pid: dict[int, Process]
    by_group: dict[int, list[Process]]


def _index(processes: Sequence[Process]) -> _Index:
    by_pid: dict[int, Process] = {}
    by_group: dict[int, list[Process]] = {}
    for process in processes:
        by_pid.setdefault(process.pid, process)
        by_group.setdefault(process.pgid, []).append(process)
    return _Index(by_pid, by_group)


class ProcessTable:
    """Process lists per machine, read once until `refresh`, so one audit asks each machine once."""

    def __init__(self, run: Runner) -> None:
        self._run = run
        self._cache: dict[str, list[Process]] = {}
        self._indexes: dict[str, _Index] = {}
        self.unreachable: dict[str, str] = {}
        """Machines that could not be listed, with the reason. Their processes count as unknown, never as gone."""

    def processes(self, machine: str) -> list[Process]:
        if machine not in self._cache:
            try:
                self._cache[machine] = list_processes(self._run, machine)
            except AdapterError as error:
                self._cache[machine] = []
                self.unreachable[machine] = str(error)
        return self._cache[machine]

    def require(self, machine: str) -> list[Process]:
        """Like `processes`, for who is about to act on an absence.

        Raises:
            AdapterError: The machine could not be listed.
        """
        found = self.processes(machine)
        if machine in self.unreachable:
            raise AdapterError(f"what runs on {machine} is unknown: {self.unreachable[machine]}")
        return found

    def find(self, machine: str, pid: int) -> Process | None:
        return self._indexed(machine).by_pid.get(pid)

    def group(self, machine: str, pgid: int) -> list[Process]:
        return self._indexed(machine).by_group.get(pgid, [])

    def _indexed(self, machine: str) -> "_Index":
        if machine not in self._indexes:
            self._indexes[machine] = _index(self.processes(machine))
        return self._indexes[machine]

    def refresh(self) -> None:
        self._indexes.clear()
        self._cache.clear()
        self.unreachable.clear()


def same_process(process: Process, started_at: float, command_prefix: str = "") -> bool:
    """A reused pid has another start time or another command; only the same start proves it is the same process."""
    return abs(process.started_at - started_at) <= START_TOLERANCE_SECONDS and process.command.startswith(
        command_prefix
    )


def local_start_time(pid: int) -> float | None:
    """Return when a process of this machine started (epoch seconds), or None when it is not running."""
    if sys.platform == "win32":
        return _windows.local_start_time(pid)
    # LIMIT: reads /proc on POSIX, so non-Linux POSIX is unsupported; lift it with a start-time probe for another system.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        state, *rest = stat[stat.rindex(")") + 2 :].split()
        boot = next(
            int(line.split()[1])
            for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
            if line.startswith("btime")
        )
        ticks = int(rest[18])
    except (OSError, ValueError, StopIteration, IndexError):
        return None
    return None if state in _DEAD_STATES else boot + ticks / os.sysconf("SC_CLK_TCK")

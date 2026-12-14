"""Watches one started process: carries its output within a limit, and ends it when time or disk runs out."""

import contextlib
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO, BinaryIO

from astronous.safety.sandbox.disk import DiskWatch
from astronous.safety.sandbox.model import Limits, Stop

TICK_SECONDS = 0.5
SILENT_TICK_SECONDS = 0.05
DRAIN_SECONDS = 2.0
BLOCK = 65536


@dataclass(frozen=True)
class Finished:
    stopped: Stop | None
    output_dropped: int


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


def supervise(
    process: subprocess.Popen[bytes],
    streams: dict[IO[bytes], BinaryIO],
    limits: Limits,
    disk: DiskWatch,
    clock: Callable[[], float],
) -> Finished:
    """Wait for the process to end, or end its group. A sink that blocks delays the limits, as a full pipe does."""
    pump = Pump(streams, limits.output)
    deadline = clock() + limits.time
    stopped = None
    try:
        while not _has_ended(process) and stopped is None:
            if pump.is_open:
                pump.move(TICK_SECONDS)
            else:
                time.sleep(SILENT_TICK_SECONDS)
            stopped = None if _has_ended(process) else _broken_limit(deadline, disk, clock)
        end_group(process)
        last = clock() + DRAIN_SECONDS
        while pump.is_open and clock() < last:
            pump.move(TICK_SECONDS)
    finally:
        end_group(process)
        pump.close()
    return Finished(stopped, pump.dropped)


def _has_ended(process: subprocess.Popen[bytes]) -> bool:
    """Look without reaping: the number of a reaped process can name the group of a stranger."""
    if process.returncode is not None:
        return True
    return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def end_group(process: subprocess.Popen[bytes]) -> None:
    """End the process and what is left of its group."""
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def _broken_limit(deadline: float, disk: DiskWatch, clock: Callable[[], float]) -> Stop | None:
    if clock() >= deadline:
        return Stop.TIME
    return Stop.DISK if disk.exceeded() else None

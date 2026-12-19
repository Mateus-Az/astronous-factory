"""Watches one started process: carries its output within a limit, and ends it when time, disk or memory runs out."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO, BinaryIO

from astronous.common.groups import Group
from astronous.safety.sandbox.disk import DiskWatch
from astronous.safety.sandbox.model import Limits, Stop
from astronous.safety.sandbox.system import JobWatch, Pump, end_group, has_ended

TICK_SECONDS = 0.5
SILENT_TICK_SECONDS = 0.05
DRAIN_SECONDS = 2.0


@dataclass(frozen=True)
class Finished:
    stopped: Stop | None
    output_dropped: int


def supervise(
    process: Group,
    streams: dict[IO[bytes], BinaryIO],
    limits: Limits,
    disk: DiskWatch,
    clock: Callable[[], float],
    job: JobWatch | None = None,
) -> Finished:
    """Wait for the process to end, or end its group. A sink that blocks delays the limits, as a full pipe does."""
    pump = Pump(streams, limits.output)
    deadline = clock() + limits.time
    stopped = None
    try:
        while not has_ended(process) and stopped is None:
            if pump.is_open:
                pump.move(TICK_SECONDS)
            else:
                time.sleep(SILENT_TICK_SECONDS)
            stopped = None if has_ended(process) else _broken_limit(deadline, disk, job, clock)
        if stopped is None and job is not None:
            stopped = job.exceeded()
        end_group(process)
        last = clock() + DRAIN_SECONDS
        while pump.is_open and clock() < last:
            pump.move(TICK_SECONDS)
    finally:
        end_group(process)
        pump.close()
    return Finished(stopped, pump.dropped)


def _broken_limit(
    deadline: float, disk: DiskWatch, job: JobWatch | None, clock: Callable[[], float]
) -> Stop | None:
    if job is not None:
        memory = job.exceeded()
        if memory is not None:
            return memory
    if clock() >= deadline:
        return Stop.TIME
    return Stop.DISK if disk.exceeded() else None

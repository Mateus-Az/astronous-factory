"""Measures what this machine has free, with a constant number of small reads, and works out what it may offer."""

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class _CpuTimes:
    idle: int
    total: int


class Sensors:
    """Reads free `cpu` in cores, and free `memory` and `disk` in bytes.

    LIMIT: it sees the whole machine, so a worker inside a container with its own limits must declare them as `capacity`.
    """

    def __init__(self, storage: Path, system: Path = Path("/proc"), cores: int | None = None) -> None:
        self._storage = storage
        self._system = system
        self._cores = cores or os.cpu_count() or 1
        self._last = self._cpu_times()
        self._free_cpu = float(self._cores)

    def measure(self) -> dict[str, float]:
        disk = os.statvfs(self._storage)
        return {
            "cpu": self._measure_cpu(),
            "memory": float(self._available_memory()),
            "disk": float(disk.f_bavail * disk.f_frsize),
        }

    def _measure_cpu(self) -> float:
        now = self._cpu_times()
        elapsed = now.total - self._last.total
        if elapsed > 0:
            self._free_cpu = round(self._cores * (now.idle - self._last.idle) / elapsed, 2)
            self._last = now
        return self._free_cpu

    def _cpu_times(self) -> _CpuTimes:
        first = (self._system / "stat").read_text(encoding="ascii").split("\n", 1)[0]
        # user nice system idle iowait irq softirq steal; guest time is already inside user.
        values = [int(value) for value in first.split()[1:9]]
        return _CpuTimes(values[3] + values[4], sum(values))

    def _available_memory(self) -> int:
        for line in (self._system / "meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
        return 0


def free_capacity(
    capacity: Mapping[str, float],
    used: Iterable[Mapping[str, float]],
    measured: Mapping[str, float],
    keep_free: Mapping[str, float],
) -> dict[str, float]:
    """Return what may be offered: the smaller of what is not promised and what is really free. Never negative.

    A resource that cannot be measured, such as a license or an accelerator, counts only by what is promised.
    """
    promised: dict[str, float] = {}
    for uses in used:
        for name, amount in uses.items():
            promised[name] = promised.get(name, 0.0) + amount
    free = {}
    for name, declared in capacity.items():
        left = declared - promised.get(name, 0.0)
        if name in measured:
            left = min(left, measured[name] - keep_free.get(name, 0.0))
        free[name] = max(0.0, left)
    return free


def is_below_reserve(measured: Mapping[str, float], keep_free: Mapping[str, float]) -> bool:
    """Tell whether the machine already ate into what must stay free, declared as a capacity or not."""
    return any(measured[name] < amount for name, amount in keep_free.items() if name in measured)

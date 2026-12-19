"""Measures what this machine has free, with a constant number of small reads, and works out what it may offer."""

import os
import shutil
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class _CpuTimes:
    idle: int
    total: int


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class _MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.GetSystemTimes.restype = wintypes.BOOL
    _kernel.GetSystemTimes.argtypes = (
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    )
    _kernel.GlobalMemoryStatusEx.restype = wintypes.BOOL
    _kernel.GlobalMemoryStatusEx.argtypes = (ctypes.POINTER(_MemoryStatus),)

    def _win_cpu_times() -> _CpuTimes:
        idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
        if not _kernel.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            raise ctypes.WinError(ctypes.get_last_error())
        idle_ticks = (int(idle.high) << 32) | int(idle.low)
        kernel_ticks = (int(kernel.high) << 32) | int(kernel.low)
        user_ticks = (int(user.high) << 32) | int(user.low)
        # On Windows, kernel time includes idle time.
        return _CpuTimes(idle_ticks, kernel_ticks + user_ticks)

    def _win_available_memory() -> int:
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if not _kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError(ctypes.get_last_error())
        return int(status.ullAvailPhys)

else:

    def _win_cpu_times() -> _CpuTimes:
        raise RuntimeError("Windows sensors are only used on Windows")

    def _win_available_memory() -> int:
        raise RuntimeError("Windows sensors are only used on Windows")


class Sensors:
    """Reads free `cpu` in cores, and free `memory` and `disk` in bytes.

    LIMIT: it sees the whole machine, so a worker inside a container with its own limits must declare them as `capacity`.
    """

    def __init__(self, storage: Path, system: Path | None = None, cores: int | None = None) -> None:
        self._storage = storage
        self._system = system if system is not None else (None if sys.platform == "win32" else Path("/proc"))
        self._cores = cores or os.cpu_count() or 1
        self._last = self._cpu_times()
        self._free_cpu = float(self._cores)

    def measure(self) -> dict[str, float]:
        return {
            "cpu": self._measure_cpu(),
            "memory": float(self._available_memory()),
            "disk": float(shutil.disk_usage(self._storage).free),
        }

    def _measure_cpu(self) -> float:
        now = self._cpu_times()
        elapsed = now.total - self._last.total
        if elapsed > 0:
            self._free_cpu = round(self._cores * (now.idle - self._last.idle) / elapsed, 2)
            self._last = now
        return self._free_cpu

    def _cpu_times(self) -> _CpuTimes:
        if self._system is None:
            return _win_cpu_times()
        first = (self._system / "stat").read_text(encoding="ascii").split("\n", 1)[0]
        # user nice system idle iowait irq softirq steal; guest time is already inside user.
        values = [int(value) for value in first.split()[1:9]]
        return _CpuTimes(values[3] + values[4], sum(values))

    def _available_memory(self) -> int:
        if self._system is None:
            return _win_available_memory()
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

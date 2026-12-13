"""Names a process of this machine so that a reused number is never taken for the original. Signals nothing."""

from dataclasses import dataclass
from pathlib import Path

# LIMIT: reads /proc, so Linux only; another system needs its own source of start times.
_PROCESSES = Path("/proc")
_BOOT_ID = _PROCESSES / "sys/kernel/random/boot_id"
_START_TIME_FIELD = 19
"""Position after the program name in `/proc/<pid>/stat`."""


@dataclass(frozen=True)
class Identity:
    pid: int
    start_time: str
    boot_id: str


def boot_id() -> str:
    return _BOOT_ID.read_text(encoding="ascii").strip()


def parse_identity(text: str) -> Identity:
    """Read a `stat` line followed by the boot id, as the launch wrapper writes them.

    Raises:
        ValueError: The text has another shape.
    """
    stat, boot = text.strip().rsplit("\n", 1)
    pid = int(stat.split(" ", 1)[0])
    return Identity(pid, _fields(stat)[_START_TIME_FIELD], boot.strip())


def is_alive(identity: Identity) -> bool:
    """Tell whether this very process is running. A zombie has already ended."""
    if identity.boot_id != boot_id():
        return False
    try:
        fields = _fields((_PROCESSES / str(identity.pid) / "stat").read_text(errors="replace"))
    except OSError:
        return False
    return fields[0] not in "ZX" and fields[_START_TIME_FIELD] == identity.start_time


def _fields(stat: str) -> list[str]:
    # The program name may hold spaces and parentheses; what follows the last one is regular.
    fields = stat.rpartition(")")[2].split()
    if len(fields) <= _START_TIME_FIELD:
        raise ValueError(f"not a process status line: {stat[:80]!r}")
    return fields

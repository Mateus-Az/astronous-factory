"""Names a process of this machine so that a reused number is never taken for the original. Signals nothing."""

from dataclasses import dataclass

from astronous.common.processes import boot_id as boot_id
from astronous.common.processes import start_time

_START_TIME_FIELD = 19
"""Position after the program name in `/proc/<pid>/stat`."""


@dataclass(frozen=True)
class Identity:
    pid: int
    start_time: str
    boot_id: str


def parse_identity(text: str) -> Identity:
    """Read a process identity written by the launch wrapper: a `/proc` stat line or `pid start`, then boot id.

    Raises:
        ValueError: The text has another shape.
    """
    first, boot = text.strip().rsplit("\n", 1)
    if ")" in first:
        pid = int(first.split(" ", 1)[0])
        started = _fields(first)[_START_TIME_FIELD]
    else:
        pid_text, started = first.split(" ", 1)
        pid = int(pid_text)
    return Identity(pid, started.strip(), boot.strip())


def is_alive(identity: Identity) -> bool:
    """Tell whether this very process is running. A zombie or exited process has already ended."""
    if not identity.start_time or identity.boot_id != boot_id():
        return False
    return start_time(identity.pid) == identity.start_time


def _fields(stat: str) -> list[str]:
    # The program name may hold spaces and parentheses; what follows the last one is regular.
    fields = stat.rpartition(")")[2].split()
    if len(fields) <= _START_TIME_FIELD:
        raise ValueError(f"not a process status line: {stat[:80]!r}")
    return fields

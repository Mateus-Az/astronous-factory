"""Names processes of this machine so that a reused number is never taken for the original. Signals nothing."""

from pathlib import Path

from astronous.common.errors import StateError

_DEAD = "ZX"


def process_handle(pid: int) -> str:
    """Return `pid:start-time` for a living process.

    Raises:
        StateError: The process does not exist, or already ended.
    """
    started = _start_time(pid)
    if not started:
        raise StateError(f"process {pid} is not running on this machine")
    return f"{pid}:{started}"


def is_process_alive(handle: str) -> bool:
    pid, _, started = handle.partition(":")
    return pid.isdecimal() and bool(started) and _start_time(int(pid)) == started


def _start_time(pid: int) -> str:
    # LIMIT: reads /proc, so Linux only; other systems need a probe of their own passed to the tracker.
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    # The program name may hold spaces and parentheses; the fields after the last one are regular.
    state, *rest = text.rpartition(")")[2].split()
    return "" if state in _DEAD else rest[18]

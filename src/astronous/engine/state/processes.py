"""Names processes of this machine so that a reused number is never taken for the original. Signals nothing."""

from astronous.common.errors import StateError
from astronous.common.processes import start_time


def process_handle(pid: int) -> str:
    """Return `pid:start-time` for a living process.

    Raises:
        StateError: The process does not exist, or already ended.
    """
    started = start_time(pid)
    if not started:
        raise StateError(f"process {pid} is not running on this machine")
    return f"{pid}:{started}"


def is_process_alive(handle: str) -> bool:
    pid, _, started = handle.partition(":")
    return pid.isdecimal() and bool(started) and start_time(int(pid)) == started

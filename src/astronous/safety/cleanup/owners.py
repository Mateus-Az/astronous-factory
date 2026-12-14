"""The register of remote work: who started a process on another machine, and until when it may run.

Whoever launches remote work writes it here, so a later cleanup can tell an orphan from a job still wanted.
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json


@dataclass(frozen=True)
class RemoteWork:
    work_id: str
    machine: str
    owner: str
    """The request the work belongs to."""
    local_pid: int
    local_started_at: float
    """Pid and start of the local process that launched it; if it is gone, nobody waits for the result."""
    remote_pid: int
    remote_started_at: float
    command_prefix: str
    folder: str
    registered_at: float
    deadline_seconds: int


class Register:
    """`remote-work.json` in the data directory, rewritten whole under a lock."""

    def __init__(self, directory: Path) -> None:
        self._file = directory / "remote-work.json"
        self._lock = directory / ".remote-work.lock"

    def all(self) -> list[RemoteWork]:
        raw = read_json(self._file, [])
        if not isinstance(raw, list):
            raise StateError(f"{self._file} must hold a list; restore it from a backup or remove it")
        try:
            return [RemoteWork(**item) for item in raw]
        except TypeError as error:
            raise StateError(
                f"{self._file} holds a record cleanup cannot read ({error}); fix or remove it"
            ) from error

    def add(self, work: RemoteWork) -> None:
        """Record work, replacing an earlier record with the same id."""
        self._change(lambda items: [*(i for i in items if i.work_id != work.work_id), work])

    def release(self, work_id: str) -> bool:
        """Forget work that ended well. Return False when it was not registered, which is not an error."""
        known = any(item.work_id == work_id for item in self.all())
        self._change(lambda items: [i for i in items if i.work_id != work_id])
        return known

    def _change(self, change: Callable[[list[RemoteWork]], list[RemoteWork]]) -> None:
        with exclusive_lock(self._lock):
            write_json(self._file, [asdict(item) for item in change(self.all())])

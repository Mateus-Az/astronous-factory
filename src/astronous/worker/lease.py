"""The right of this machine to run its jobs, counted with a clock that also runs while the machine sleeps."""

import time
from dataclasses import dataclass
from pathlib import Path

from astronous.adapters.identity import boot_id
from astronous.common.errors import StateError
from astronous.common.files import read_json


def boot_clock() -> float:
    """Seconds since this machine started, sleep included; only differences mean anything."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


@dataclass(frozen=True)
class Lease:
    deadline: float | None = None
    """None until the coordinator accepted this machine for the first time."""

    def renewed(self, sent_at: float, lease_s: float) -> "Lease":
        """Count from the moment the accepted request was sent: the coordinator may have counted from there."""
        return Lease(max(sent_at + lease_s, self.deadline or 0.0))

    def is_held(self, now: float) -> bool:
        return self.deadline is not None and now < self.deadline

    def is_lost(self, now: float) -> bool:
        return self.deadline is not None and now >= self.deadline


def save_lease(path: Path, lease: Lease) -> None:
    """Remember the deadline for a worker that restarts. It needs no disk flush: a new boot voids it anyway."""
    if lease.deadline is None:
        return
    temporary = path.with_suffix(".new")
    temporary.write_text(f'{{"deadline": {lease.deadline}, "boot_id": "{boot_id()}"}}', encoding="ascii")
    temporary.replace(path)


def load_lease(path: Path) -> Lease:
    """Return the lease of the previous worker. After another boot there is none: nothing it started is alive."""
    try:
        stored = read_json(path)
    except StateError:
        # Only a power cut can leave half a file here, and that is another boot too.
        return Lease()
    return Lease(stored["deadline"]) if stored and stored["boot_id"] == boot_id() else Lease()

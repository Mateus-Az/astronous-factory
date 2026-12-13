"""What the worker and every adapter agree on: start, attach, observe, stop. Holds no behavior.

An adapter reports what happened. Whether the work is good, too slow or too quiet is decided by the worker.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from astronous.adapters.events import Cause, Pause, Signals, WindowReading
from astronous.adapters.model import Assignment
from astronous.adapters.output import OutputReader
from astronous.adapters.process import GroupProcess


@dataclass(frozen=True)
class StepResult:
    name: str
    variant: str
    status: str
    """passed, failed, skipped, or launch when it could not be started."""
    exit_code: int | None
    duration_s: float
    start: int
    """First byte of its part of the output file."""
    end: int


@dataclass(frozen=True)
class Observation:
    running: bool
    activity: int
    """Grows while the work writes anything. Equal values over time mean silence."""
    cause: Cause = Cause.OK
    """Only means something when `running` is False."""
    exit_code: int | None = None
    was_killed: bool = False
    """Ended by a SIGKILL that may have come from the system, as when memory runs out."""
    session: str = ""
    pause: Pause | None = None
    usage: Mapping[str, Any] = field(default_factory=dict)
    quota: Mapping[str, WindowReading] = field(default_factory=dict)
    """What the work said about the quota of its account, by window."""
    steps: tuple[StepResult, ...] = ()
    reason: str = ""
    """Why the worker ended it, when the cause alone does not say."""


@dataclass
class Handle:
    """Work in progress. `process` may be waited on; the rest belongs to the adapter that made it."""

    process: GroupProcess
    reader: OutputReader
    signals: Signals = field(default_factory=Signals)


class Adapter(Protocol):
    """What the worker needs from every kind of work; one shared test holds each implementation to it."""

    @property
    def silence_s(self) -> float | None:
        """How long the work may write nothing; None when silence is normal."""

    @property
    def first_output_s(self) -> float | None:
        """How long the work may take to write its first byte; None when that has no limit of its own."""

    def start(self, assignment: Assignment, folder: Path) -> Handle:
        """Start the work once; `folder` must exist and remembers it.

        Raises:
            AdapterError: It was started before in this folder, or it cannot start.
        """

    def attach(self, folder: Path) -> Handle | None:
        """Find work started in `folder` earlier, running or ended; None when it never began and never will."""

    def observe(self, handle: Handle) -> Observation:
        """Say what is known now. The cost follows what was written since the last call."""

    def stop(self, handle: Handle) -> None:
        """End the work and its whole process group. Harmless when it already ended."""

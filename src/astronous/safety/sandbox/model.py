"""Values of the sandbox: what is protected, what a task asks for, what was really enforced."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import IntEnum, StrEnum
from pathlib import Path
from typing import Any, Protocol

SANDBOX_HOME = Path("/agent")
"""Home directory inside a backend that hides the real one."""


class Protection(StrEnum):
    """One promise a backend keeps for everything the command starts."""

    FILES = "files"
    """Only granted paths exist; only writable grants can change."""
    NETWORK = "network"
    """Only the listed hosts can be reached."""
    LIFETIME = "lifetime"
    """Nothing survives the command."""
    CRASH = "crash"
    """Nothing survives for long when the sandbox itself is killed."""
    MEMORY = "memory"
    CPU = "cpu"
    PROCESSES = "processes"


class Level(IntEnum):
    """Each level keeps every promise of the one before it."""

    PLAIN = 0
    ISOLATED = 1
    STRICT = 2

    @property
    def label(self) -> str:
        return self.name.lower()


ISOLATION = frozenset({Protection.FILES, Protection.NETWORK, Protection.LIFETIME})
CONTROL = frozenset({Protection.MEMORY, Protection.CPU, Protection.PROCESSES})


def level_of(protections: frozenset[Protection]) -> Level:
    if protections >= ISOLATION | CONTROL:
        return Level.STRICT
    return Level.ISOLATED if protections >= ISOLATION else Level.PLAIN


class Stop(StrEnum):
    """Why the sandbox ended a command that had not finished."""

    TIME = "time"
    DISK = "disk"
    MEMORY = "memory"


@dataclass(frozen=True)
class Limits:
    """Sizes are bytes, time is seconds, cpu is a number of cores."""

    cpu: float
    memory: int
    processes: int
    open_files: int
    disk: int
    keep_free: int
    temporary: int
    output: int
    time: float


@dataclass(frozen=True)
class Role:
    writes_workspace: bool
    protected: tuple[str, ...]
    hosts: tuple[str, ...]
    limits: Limits


@dataclass(frozen=True)
class Task:
    """One command and the only things it may touch, beyond what its role already grants."""

    role: str
    workspace: Path
    command: tuple[str, ...]
    readable: tuple[Path, ...] = ()
    writable: tuple[Path, ...] = ()
    hosts: tuple[str, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Mount:
    """A real path of the machine and where the command sees it."""

    source: Path
    target: Path
    writable: bool


@dataclass(frozen=True)
class Plan:
    """A task after every decision: backends translate it and decide nothing."""

    run_id: str
    folder: Path
    command: tuple[str, ...]
    workspace: Path
    mounts: tuple[Mount, ...]
    environment: Mapping[str, str]
    limits: Limits
    gate: Path | None


@dataclass(frozen=True)
class Launch:
    """What to start. The environment is the one of the first program in `argv`."""

    argv: tuple[str, ...]
    environment: Mapping[str, str]
    job_limits: Limits | None = None


class Backend(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def protections(self) -> frozenset[Protection]: ...

    def launch(self, plan: Plan) -> Launch: ...

    def end(self, plan: Plan) -> Stop | None:
        """End everything left of the run, and tell which limit the backend enforced, if any."""


@dataclass(frozen=True)
class Evidence:
    """What was enforced and what happened. It names variables and paths, never their content."""

    run_id: str
    role: str
    backend: str
    level: str
    minimum: str
    protections: tuple[str, ...]
    not_protected: tuple[str, ...]
    workspace: str
    readable: tuple[str, ...]
    writable: tuple[str, ...]
    hosts: tuple[str, ...]
    refused_hosts: tuple[str, ...]
    environment: tuple[str, ...]
    limits: Limits
    exit_code: int
    stopped: str | None
    seconds: float
    output_dropped: int
    protected_created: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

"""The validated configuration as immutable values. Reads nothing and checks nothing.

Durations are seconds, sizes are bytes, and every reference between sections exists.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.engine.flow import Flow

Resources = Mapping[str, int]
"""Amount of each resource a machine has or a job asks for. `agent`, `cpu` and `memory` are only names."""

HOLD_ALL = "all"
"""Name that stands for the whole machine in `hold`."""


@dataclass(frozen=True)
class Factory:
    host: str
    port: int
    worker_secret: Path
    operator_secret: Path
    lease: float
    heartbeat: float
    agents: int
    queued_requests: int
    expose: bool = False
    hosts: tuple[str, ...] = ()
    """Extra values of the `Host` header the coordinator accepts, for workers that reach it by another name."""


@dataclass(frozen=True)
class Adapter:
    name: str
    settings: Mapping[str, Any]
    """As written, so that it can travel to a worker; `astronous.adapters` gives it a meaning."""


@dataclass(frozen=True)
class Provider:
    name: str
    adapter: str
    models: tuple[str, ...]
    agents: int
    uses: Resources = field(default_factory=dict)
    """What one agent of this provider takes from its machine."""


@dataclass(frozen=True)
class Account:
    name: str
    provider: str
    home: str
    """Unexpanded: `~` belongs to the machine where the agent runs."""
    machines: tuple[str, ...]
    agents: int
    enabled: bool = False
    ceilings: Mapping[str, float] = field(default_factory=dict)
    """Quota window to the percentage above which the account takes no new work."""


@dataclass(frozen=True)
class Machine:
    name: str
    capacity: Resources
    keep_free: Resources = field(default_factory=dict)
    wrap: tuple[str, ...] = ()
    """Command prefix that limits what an agent may use, with `{memory}` as placeholder."""
    sandbox: str = ""
    """Least level of isolation for everything a job runs there; empty runs without a sandbox."""
    workspaces: Mapping[str, Any] = field(default_factory=dict)
    """Limits of its pool of copies, as written."""
    hold: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Resource, or `all`, to the program whose exit code 0 says that the owner of the machine needs it now."""
    reference: bool = False
    """Only a reference machine produces the test result that counts."""
    paid: bool = False


@dataclass(frozen=True)
class Step:
    name: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class PoolMachine:
    """A machine without a worker, which only the command of a gate reaches."""

    name: str
    slots: int
    wait: float = 0.0
    """Seconds that a job stays behind its full slots before it may go to the next machine."""


@dataclass(frozen=True)
class Gate:
    name: str
    steps: tuple[Step, ...]
    timeout: float
    uses: Resources = field(default_factory=dict)
    variants: tuple[str, ...] = ()
    files: str = ""
    """Pattern of the evidence each variant must leave, with `{variant}` as placeholder."""
    unavailable: tuple[int, ...] = ()
    """Exit codes of a step that mean "its machine failed", so nobody changes the code because of them."""
    ran: str = ""
    """File in the project where the steps write the tests they ran, one per line; empty to check nothing."""
    pool: tuple[PoolMachine, ...] = ()
    """Machines its steps may use, best first; empty when they need none."""


@dataclass(frozen=True)
class Project:
    name: str
    repository: str
    base: str
    flow: str
    gates: Mapping[str, str]
    """Flow job (`gate`, `tests`, `evidence`) to the name of its gate."""
    weight: int
    agents: int
    open_requests: int
    """Requests that may have started and not ended."""
    reviewers: tuple[str, ...] = ()
    profiles: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Profile to the file areas it covers."""
    workspace: Mapping[str, Any] | None = None
    """Settings of its copies in the pool, as written; without them each job makes a checkout of its own."""
    enabled: bool = True
    areas: str = "optional"
    """`required` refuses a request that a person sends without areas."""
    accounts: tuple[str, ...] = ()
    """The only accounts that may work on it; empty allows every one."""
    group: str = ""
    """The project of the file that this repository belongs to; empty when the project is one repository."""
    approves_itself: bool = False
    """The factory answers the approval of a batch whose tests and evidence passed on its commit."""


@dataclass(frozen=True)
class Configuration:
    path: Path
    hash: str
    factory: Factory
    people: Mapping[str, tuple[str, ...]]
    adapters: Mapping[str, Adapter]
    providers: Mapping[str, Provider]
    accounts: Mapping[str, Account]
    machines: Mapping[str, Machine]
    flows: Mapping[str, Flow]
    gates: Mapping[str, Gate]
    projects: Mapping[str, Project]
    rules: Mapping[str, Mapping[str, Any]]
    """Settings of each library module, handed over as written."""

    @property
    def pool_machines(self) -> dict[str, PoolMachine]:
        """Return the machines of every pool by name; gates that share one agree about its slots."""
        return {machine.name: machine for gate in self.gates.values() for machine in gate.pool}


@dataclass(frozen=True)
class Loaded:
    configuration: Configuration
    warnings: tuple[str, ...] = ()

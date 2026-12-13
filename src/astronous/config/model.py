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


@dataclass(frozen=True)
class Machine:
    name: str
    capacity: Resources
    keep_free: Resources = field(default_factory=dict)
    wrap: tuple[str, ...] = ()
    """Command prefix that limits what an agent may use, with `{memory}` as placeholder."""
    reference: bool = False
    """Only a reference machine produces the test result that counts."""
    paid: bool = False


@dataclass(frozen=True)
class Step:
    name: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class Gate:
    name: str
    steps: tuple[Step, ...]
    timeout: float
    uses: Resources = field(default_factory=dict)
    variants: tuple[str, ...] = ()
    files: str = ""
    """Pattern of the evidence each variant must leave, with `{variant}` as placeholder."""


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
    reviewers: tuple[str, ...] = ()
    profiles: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Profile to the file areas it covers."""
    enabled: bool = True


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


@dataclass(frozen=True)
class Loaded:
    configuration: Configuration
    warnings: tuple[str, ...] = ()

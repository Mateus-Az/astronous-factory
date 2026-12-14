"""How much of each resource may be in use, and how much is. Reads no table and chooses nothing.

Resources are names: `factory`, `project:<id>`, `open_requests:<project>`, `provider:<id>`, `account:<id>` and
`machine:<id>/<resource>` and `pool:<machine>`, the slots of a machine that only the command of a gate reaches.
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import Lock

from astronous.config.model import HOLD_ALL, Configuration, Machine
from astronous.engine.situation import OPEN_REQUESTS
from astronous.routing.usage import AccountForecast

READINGS_BEFORE_DOUBT = 3
"""Heartbeats without a reading after which nothing new goes to a machine."""

FACTORY = "factory"
POOL = "pool:"


class Pools:
    """What the open jobs and requests use. Kept by the key of each, so that taking or releasing twice changes nothing."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._jobs: dict[str, Mapping[str, int]] = {}
        self._used: Counter[str] = Counter()

    def take(self, job: str, uses: Mapping[str, int]) -> None:
        with self._lock:
            if job not in self._jobs:
                self._jobs[job] = dict(uses)
                self._used.update(uses)

    def release(self, job: str) -> Mapping[str, int]:
        """Return what the job used; empty when it was not open."""
        with self._lock:
            uses = self._jobs.pop(job, {})
            for resource, count in uses.items():
                self._used[resource] -= count
                if not self._used[resource]:
                    del self._used[resource]
            return uses

    def used(self) -> dict[str, int]:
        with self._lock:
            return dict(self._used)


@dataclass(frozen=True)
class MachineStatus:
    state: str = "active"
    lease_until: float = 0.0
    seen_at: float = 0.0
    free: Mapping[str, float] = field(default_factory=dict)
    """What the machine measured as free."""
    held: Mapping[str, int] = field(default_factory=dict)
    """What the jobs that were running at that moment had reserved; the measure already counts their use."""
    holds: Mapping[str, str] = field(default_factory=dict)
    """What its owner answered for each resource with a `hold`: why it is kept, or an empty text."""


@dataclass(frozen=True)
class AccountStatus:
    paused_until: float = 0.0
    reason: str = ""
    quota: tuple[AccountForecast, ...] = ()
    """What was read about each of its quota windows; empty when nobody reads it."""

    @property
    def room(self) -> float | None:
        """Percent left below the nearest ceiling; None without a reading of the present window."""
        rooms = [
            item.ceiling_pct - item.used_pct
            for item in self.quota
            if item.used_pct is not None and not item.renewed_since_read
        ]
        return min(rooms, default=None)


@dataclass(frozen=True)
class PoolStatus:
    """What the last job said about a machine of a pool that did not take its work."""

    away_until: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class Limit:
    value: int
    reason: str = ""


@dataclass(frozen=True)
class Fleet:
    """The configuration together with what is known about machines and accounts at one moment."""

    configuration: Configuration
    machines: Mapping[str, MachineStatus]
    accounts: Mapping[str, AccountStatus]
    now: float
    paused_projects: Mapping[str, str] = field(default_factory=dict)
    """Project to who paused it and why."""
    pool_machines: Mapping[str, PoolStatus] = field(default_factory=dict)

    def account_obstacle(self, name: str) -> str:
        """Say why an account takes no work; empty when it does."""
        status = self.accounts.get(name, AccountStatus())
        if not self.configuration.accounts[name].enabled:
            return "a person has not enabled it"
        if status.paused_until > self.now:
            return f"paused: {status.reason}"
        spent = [item for item in status.quota if item.status == "exhausted"]
        return "; ".join(
            f"{item.window} at {item.used_pct:g}%, its ceiling is {item.ceiling_pct:g}%" for item in spent
        )

    def machine_obstacle(self, name: str) -> str:
        """Say why a machine takes no new work; empty when it does."""
        status = self.machines.get(name, MachineStatus())
        if status.state != "active":
            return f"it is {status.state}"
        if status.lease_until <= self.now:
            return "its worker is not connected"
        if self.now - status.seen_at > READINGS_BEFORE_DOUBT * self.configuration.factory.heartbeat:
            return "there is no recent reading"
        if reason := self.hold_reason(name, HOLD_ALL):
            return reason
        keep_free = self.configuration.machines[name].keep_free
        low = [item for item, floor in keep_free.items() if status.free.get(item, floor) < floor]
        return f"less free {', '.join(sorted(low))} than `keep_free` asks" if low else ""

    def away_until(self, name: str) -> float:
        """Return when a machine of a pool may be asked again; 0 when it may be asked now."""
        until = self.pool_machines.get(name, PoolStatus()).away_until
        return until if until > self.now else 0.0

    def hold_reason(self, name: str, resource: str) -> str:
        """Say why the owner of a machine keeps a resource, or `all`; empty when new work may take it."""
        if resource not in self.configuration.machines[name].hold:
            return ""
        answers = self.machines.get(name, MachineStatus()).holds
        reason = answers.get(resource, "its owner was not asked yet")
        return f"on hold: {reason}" if reason else ""


def all_limits(fleet: Fleet) -> dict[str, Limit]:
    """Return the limit of every resource the configuration names. One that is missing must count as 0."""
    configuration = fleet.configuration
    limits = {FACTORY: Limit(configuration.factory.agents)}
    for project in configuration.projects.values():
        pause = fleet.paused_projects.get(project.name)
        closed = f"paused: {pause}" if pause else "" if project.enabled else "it is not enabled"
        limits[f"project:{project.name}"] = Limit(0 if closed else project.agents, closed)
        limits[f"{OPEN_REQUESTS}{project.name}"] = Limit(project.open_requests)
    for provider in configuration.providers.values():
        limits[f"provider:{provider.name}"] = Limit(provider.agents)
    for account in configuration.accounts.values():
        obstacle = fleet.account_obstacle(account.name)
        limits[f"account:{account.name}"] = Limit(0 if obstacle else account.agents, obstacle)
    for machine in configuration.machines.values():
        limits |= _machine_limits(fleet, machine)
    for name, pool_machine in configuration.pool_machines.items():
        is_away = fleet.away_until(name) > 0
        reason = fleet.pool_machines[name].reason if is_away else ""
        limits[f"{POOL}{name}"] = Limit(0 if is_away else pool_machine.slots, reason)
    return limits


def _machine_limits(fleet: Fleet, machine: Machine) -> dict[str, Limit]:
    closed = fleet.machine_obstacle(machine.name)
    status = fleet.machines.get(machine.name, MachineStatus())
    limits = {}
    for resource, declared in machine.capacity.items():
        obstacle = closed or fleet.hold_reason(machine.name, resource)
        limit = Limit(0, obstacle) if obstacle else _measured_limit(machine, status, resource, declared)
        limits[f"machine:{machine.name}/{resource}"] = limit
    return limits


def _measured_limit(machine: Machine, status: MachineStatus, resource: str, declared: int) -> Limit:
    """Combine what was declared with what was measured.

    Jobs placed after the reading are not in `held`, so they count in full and a stale reading never lets two
    jobs take the same free memory.
    """
    if resource not in status.free:
        return Limit(declared)
    measured = int(status.held.get(resource, 0) + status.free[resource]) - machine.keep_free.get(resource, 0)
    if measured < declared:
        return Limit(max(measured, 0), "limited by the last reading")
    return Limit(declared)

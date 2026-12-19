"""Values the machine router works with: what is configured, measured, requested and remembered. No decision here."""

from dataclasses import dataclass
from typing import Literal

from astronous.common.errors import ConfigError

State = Literal["ready", "preparing", "out"]


@dataclass(frozen=True)
class WorkKind:
    """One kind of work. `measures_time` work only runs on the reference environment."""

    uses_gpu: bool = False
    measures_time: bool = False


@dataclass(frozen=True)
class MinimumFree:
    """Resources that must stay free. None means "do not check", for a machine that does not report it."""

    disk_gb: float | None = None
    memory_gb: float | None = None
    gpu_memory_gb: float | None = None


@dataclass(frozen=True)
class Policy:
    """Limits that apply to every machine. The values and their reasons are in `defaults.yaml`."""

    minimum_free: MinimumFree
    max_sample_age_seconds: float
    max_sample_gap_seconds: float
    recent_choice_seconds: float
    preparation_minutes: float
    probe_failures_to_exclude: int
    idle_cpu_percent: float
    idle_gpu_percent: float
    idle_window_minutes: float
    idle_paid_bonus: float
    expired_reservation_kept_hours: float
    reference_environment: str | None = None


@dataclass(frozen=True)
class Machine:
    """One catalog entry.

    `gpu_host` is separate from `host` because a build container often cannot see the GPU its host has.
    A slot limit of None means the catalog sets no limit. `urgent_slots` are extra and only serve urgent requests.
    """

    id: str
    host: str
    name: str | None = None
    gpu_host: str | None = None
    enabled: bool = True
    environment: str | None = None
    work: tuple[str, ...] = ()
    paid: bool = False
    hourly_cost: float | None = None
    currency: str | None = None
    cpu_count: int | None = None
    cpu_slots: int | None = None
    gpu_slots: int | None = None
    urgent_slots: int = 0
    max_jobs: int = 4
    memory_per_job_gb: float = 2.5
    minimum_free: MinimumFree = MinimumFree()

    @property
    def is_paid(self) -> bool:
        return self.paid or bool(self.hourly_cost)

    def slot_limit(self, uses_gpu: bool) -> int | None:
        return self.gpu_slots if uses_gpu else self.cpu_slots


@dataclass(frozen=True)
class Catalog:
    machines: dict[str, Machine]
    work_kinds: dict[str, WorkKind]
    policy: Policy

    def machine(self, machine_id: str) -> Machine:
        if machine_id not in self.machines:
            raise ConfigError(f"machine {machine_id!r} is not in the catalog; add it under machines")
        return self.machines[machine_id]

    def work_kind(self, work: str) -> WorkKind:
        if work not in self.work_kinds:
            known = ", ".join(sorted(self.work_kinds))
            raise ConfigError(f"unknown work {work!r}; use one of {known} or add it under work_kinds")
        return self.work_kinds[work]


@dataclass(frozen=True)
class Sample:
    """One reading of a machine. None means "not measured", which never counts as free capacity.

    `build_speed` is the work one core finishes per minute, measured by a benchmark job; only the ratio between
    machines matters, so any unit works while every machine uses the same one.
    """

    measured_at: float | None
    reachable: bool
    load1: float | None = None
    cpu_count: float | None = None
    build_speed: float | None = None
    cpu_percent: float | None = None
    gpu_percent: float | None = None
    free_disk_gb: float | None = None
    free_memory_gb: float | None = None
    free_gpu_memory_gb: float | None = None
    queue: float | None = None
    cpu_slots_used: float | None = None
    gpu_slots_used: float | None = None


@dataclass(frozen=True)
class Availability:
    """What people and probes said about a machine, kept across restarts."""

    state: State = "ready"
    since: float = 0
    reason: str = ""
    probe_failures: int = 0
    probed_at: float | None = None


@dataclass(frozen=True)
class RecentChoice:
    machine_id: str
    chosen_at: float


@dataclass(frozen=True)
class WorkRequest:
    """What needs a machine. A `pinned` request runs on that machine or not at all."""

    work: str
    pinned: str | None = None
    urgent: bool = False
    reference_environment_only: bool = False
    free_disk_gb: float = 0
    free_gpu_memory_gb: float = 0


@dataclass(frozen=True)
class ReservationRequest:
    """Who asks for a slot. `pid` and `process_started_at` together identify the process on that machine."""

    machine_id: str
    work: str
    owner: str
    pid: int
    process_started_at: float
    seconds: float = 900
    urgent: bool = False


@dataclass(frozen=True)
class Reservation:
    id: str
    machine_id: str
    uses_gpu: bool
    slot: int
    work: str
    owner: str
    pid: int
    process_started_at: float
    expires_at: float

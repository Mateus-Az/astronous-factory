"""Says which machines cannot be used and what is missing. Reads what is known; contacts and changes nothing."""

from dataclasses import dataclass
from typing import Literal

from astronous.routing.machines.eligibility import environment_difference, exclusion, general_shortages
from astronous.routing.machines.fleet import Fleet
from astronous.routing.machines.model import Machine


@dataclass(frozen=True)
class MachineHealth:
    """A failure keeps the machine from working; a warning only limits it or needs a look."""

    machine_id: str
    failures: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def status(self) -> Literal["failure", "warning", "ok"]:
        if self.failures:
            return "failure"
        return "warning" if self.warnings else "ok"


def diagnose(fleet: Fleet) -> list[MachineHealth]:
    """Return one entry per enabled machine, and one per machine that reports but is not in the catalog."""
    expired = _expired_reservations(fleet)
    machines = sorted(fleet.catalog.machines.values(), key=lambda machine: machine.id)
    listed = [_health(item, fleet, expired.get(item.id, [])) for item in machines if item.enabled]
    unlisted = [
        MachineHealth(machine_id, warnings=("reports readings but is not in the catalog: receives no work",))
        for machine_id in fleet.unlisted
    ]
    return listed + unlisted


def _health(machine: Machine, fleet: Fleet, expired: list[str]) -> MachineHealth:
    excluded = exclusion(machine, fleet)
    warnings = [*expired, *_catalog_warnings(machine, fleet), *_reading_warnings(machine, fleet)]
    if excluded and excluded.expected:
        return MachineHealth(machine.id, warnings=(excluded.reason, *warnings))
    failures = [excluded.reason] if excluded else general_shortages(machine, fleet.samples[machine.id])
    return MachineHealth(machine.id, tuple(failures), tuple(warnings))


def _expired_reservations(fleet: Fleet) -> dict[str, list[str]]:
    expired: dict[str, list[str]] = {}
    for item in sorted(fleet.reservations, key=lambda reservation: reservation.id):
        if item.expires_at <= fleet.now:
            text = f"reservation {item.id} expired: owner {item.owner}, pid {item.pid}"
            expired.setdefault(item.machine_id, []).append(text)
    return expired


def _catalog_warnings(machine: Machine, fleet: Fleet) -> list[str]:
    warnings = environment_difference(machine, fleet.catalog.policy)
    if not machine.work:
        warnings.append("no work listed: receives nothing")
    if machine.is_paid and machine.hourly_cost is None:
        warnings.append("hourly_cost missing: idle cost cannot be estimated")
    return warnings


def _reading_warnings(machine: Machine, fleet: Fleet) -> list[str]:
    sample = fleet.samples.get(machine.id)
    if sample is None:
        return []
    warnings = []
    if sample.load1 is None and sample.cpu_percent is None:
        warnings.append("load and CPU not measured: only slots decide")
    does_gpu_work = any(fleet.catalog.work_kinds[work].uses_gpu for work in machine.work)
    if does_gpu_work and sample.gpu_percent is None:
        warnings.append("GPU not measured")
    return warnings

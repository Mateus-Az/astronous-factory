"""Decides whether a machine may receive work now, and says why not. Does not rank machines."""

from dataclasses import dataclass, replace

from astronous.routing.machines.fleet import Fleet
from astronous.routing.machines.model import Availability, Machine, MinimumFree, Policy, Sample, WorkRequest

_READINGS = (
    ("free disk", "disk_gb", "free_disk_gb"),
    ("free memory", "memory_gb", "free_memory_gb"),
    ("free GPU memory", "gpu_memory_gb", "free_gpu_memory_gb"),
)


@dataclass(frozen=True)
class Exclusion:
    """Why a machine is out for any work. `expected` marks a pause that should end without help."""

    reason: str
    expected: bool = False


def exclusion(machine: Machine, fleet: Fleet) -> Exclusion | None:
    """Return why the machine cannot take any work now, or None."""
    if not machine.enabled:
        return Exclusion("disabled in the catalog", expected=True)
    state = fleet.availability.get(machine.id, Availability())
    return _state_exclusion(state, fleet) or _sample_exclusion(fleet.samples.get(machine.id), fleet)


def general_shortages(machine: Machine, sample: Sample) -> list[str]:
    """Return the minimums the machine misses for any kind of work; GPU memory only matters to GPU work."""
    return _shortages(replace(machine.minimum_free, gpu_memory_gb=None), sample)


def rejections(machine: Machine, request: WorkRequest, fleet: Fleet) -> list[str]:
    """Return every reason this machine cannot take this request; an empty list means it can."""
    if request.work not in machine.work:
        return [f"does not do {request.work}"]
    if excluded := exclusion(machine, fleet):
        return [excluded.reason]
    kind = fleet.catalog.work_kind(request.work)
    reasons = _shortages(_needs(machine, request, kind.uses_gpu), fleet.samples[machine.id])
    if kind.measures_time or request.reference_environment_only:
        reasons += environment_difference(machine, fleet.catalog.policy)
    slots = fleet.slots(machine, kind.uses_gpu, request.urgent)
    if slots and slots.free <= 0:
        reasons.append(f"no free slot (limit {slots.total})")
    return reasons


def environment_difference(machine: Machine, policy: Policy) -> list[str]:
    """Return a one-item list when results from this machine may differ from the reference environment."""
    reference = policy.reference_environment
    if reference is None or machine.environment == reference:
        return []
    return [f"environment {machine.environment or 'unknown'} differs from the reference {reference}"]


def _state_exclusion(state: Availability, fleet: Fleet) -> Exclusion | None:
    policy = fleet.catalog.policy
    if state.state == "out":
        return Exclusion(f"marked out: {state.reason or 'no reason given'}")
    if state.state == "preparing":
        overdue = fleet.now - state.since > policy.preparation_minutes * 60
        return Exclusion("preparation overdue") if overdue else Exclusion("preparing", expected=True)
    if state.probe_failures >= policy.probe_failures_to_exclude:
        return Exclusion(f"out after {state.probe_failures} failed probes in a row")
    if state.probe_failures and fleet.now - (state.probed_at or 0) <= policy.max_sample_age_seconds:
        return Exclusion("last probe failed", expected=True)
    return None


def _sample_exclusion(sample: Sample | None, fleet: Fleet) -> Exclusion | None:
    if sample is None:
        return Exclusion("no reading")
    if not sample.reachable:
        return Exclusion("unreachable in the last reading")
    return None if fleet.is_fresh(sample) else Exclusion("reading expired")


def _needs(machine: Machine, request: WorkRequest, uses_gpu: bool) -> MinimumFree:
    floor = machine.minimum_free
    gpu_memory = max(floor.gpu_memory_gb or 0, request.free_gpu_memory_gb) if uses_gpu else None
    disk = max(floor.disk_gb or 0, request.free_disk_gb)
    return replace(floor, disk_gb=disk, gpu_memory_gb=gpu_memory)


def _shortages(needs: MinimumFree, sample: Sample) -> list[str]:
    reasons = []
    for label, need_name, reading_name in _READINGS:
        need, reading = getattr(needs, need_name), getattr(sample, reading_name)
        if need and reading is None:
            reasons.append(f"{label} not measured (minimum {need:g} GB)")
        elif need and reading < need:
            reasons.append(f"{label} {reading:g} GB is below the minimum {need:g} GB")
    return reasons

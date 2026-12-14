"""Chooses the machine with the most measured headroom for one request. Pure: the same fleet gives the same choice.

Headroom is the free share of a machine scaled by its size, cores times measured build speed, so a busy large
machine can beat an idle small one."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from astronous.routing.machines.eligibility import environment_difference, rejections
from astronous.routing.machines.fleet import Fleet
from astronous.routing.machines.model import Machine, Policy, Sample, WorkRequest

_LOAD_WEIGHT, _USAGE_WEIGHT, _SLOT_WEIGHT = 0.4, 0.3, 0.3


@dataclass(frozen=True)
class Alternative:
    machine_id: str
    headroom: float


@dataclass(frozen=True)
class Rejection:
    machine_id: str
    reason: str


@dataclass(frozen=True)
class Choice:
    """The answer to a request. Without a machine, `machine_id` is None and `reason` says why."""

    reason: str
    machine_id: str | None = None
    host: str | None = None
    jobs: int | None = None
    headroom: float | None = None
    warnings: tuple[str, ...] = ()
    alternatives: tuple[Alternative, ...] = ()
    rejected: tuple[Rejection, ...] = ()


def choose(request: WorkRequest, fleet: Fleet) -> Choice:
    """Pick a machine, or explain why none can take the request. A pinned request never moves elsewhere.

    Raises:
        ConfigError: The kind of work or the pinned machine does not exist.
    """
    fleet.catalog.work_kind(request.work)
    fractions: list[tuple[float, Machine]] = []
    rejected: list[Rejection] = []
    for machine in _considered(request, fleet):
        reasons = rejections(machine, request, fleet)
        fraction = None if reasons else free_fraction(machine, request, fleet)
        if fraction is None:
            rejected.append(Rejection(machine.id, "; ".join(reasons) or "load, CPU and slots not measured"))
        else:
            fractions.append((fraction, machine))
    if not fractions:
        return Choice(_nothing_fits(request, rejected), rejected=tuple(rejected))
    reach = _reach([machine for _, machine in fractions], fleet)
    ranked = [(_score(fraction, machine, reach, fleet), machine) for fraction, machine in fractions]
    # Machines arrive ordered by id and the sort is stable, so a full tie goes to the lowest id.
    ranked.sort(key=lambda item: _rank(item, fleet))
    best_score, best = ranked[0]
    return replace(
        _describe(best, request, fleet),
        headroom=best_score,
        alternatives=tuple(Alternative(machine.id, score) for score, machine in ranked[1:]),
        rejected=tuple(rejected),
    )


def free_fraction(machine: Machine, request: WorkRequest, fleet: Fleet) -> float | None:
    """Return the measured free share of one machine, 0 to 1, divided by the queue.

    None means nothing was measured, so nothing can be claimed. The share says nothing about size: see `_reach`.
    """
    uses_gpu = fleet.catalog.work_kind(request.work).uses_gpu
    sample, queue = fleet.samples[machine.id], fleet.queue(machine)
    load, usage = _free_load(machine, sample), _free_usage(machine, sample, uses_gpu)
    slots = fleet.slots(machine, uses_gpu, request.urgent)
    free_slots = None if slots is None else slots.free / max(1, slots.total)
    if load is None and usage is None:
        # Only slots are known: the unmeasured load is worth zero, not "free".
        return None if free_slots is None else _SLOT_WEIGHT * free_slots / (1 + queue)
    parts = [(_LOAD_WEIGHT, load), (_USAGE_WEIGHT, usage), (_SLOT_WEIGHT, free_slots)]
    known = [(weight, value) for weight, value in parts if value is not None]
    average = sum(weight * value for weight, value in known) / sum(weight for weight, _ in known)
    return average / (1 + queue)


def is_idle(sample: Sample, policy: Policy) -> bool:
    """Return whether CPU and, when measured, GPU are under the idle limits."""
    if sample.cpu_percent is None or sample.cpu_percent > policy.idle_cpu_percent:
        return False
    return sample.gpu_percent is None or is_gpu_idle(sample, policy)


def is_gpu_idle(sample: Sample, policy: Policy) -> bool:
    return sample.gpu_percent is not None and sample.gpu_percent <= policy.idle_gpu_percent


def safe_jobs(machine: Machine, sample: Sample) -> int:
    """Return how many parallel jobs fit in the free memory and the processors; memory runs out first."""
    limits = [machine.max_jobs]
    if sample.free_memory_gb is not None:
        limits.append(max(2, int(sample.free_memory_gb // machine.memory_per_job_gb)))
    if cpu_count := sample.cpu_count or machine.cpu_count:
        limits.append(int(cpu_count))
    return max(1, min(limits))


def _score(fraction: float, machine: Machine, reach: Mapping[str, float], fleet: Fleet) -> float:
    """Free share scaled by size, plus the bonus for a paid machine standing idle."""
    bonus = fleet.catalog.policy.idle_paid_bonus if _is_paid_and_idle(machine, fleet) else 0
    return round(fraction * reach[machine.id] + bonus, 3)


def _reach(machines: Sequence[Machine], fleet: Fleet) -> dict[str, float]:
    """Return each machine's compute, cores times measured speed, as a share of the largest candidate.

    A share of 0.3 free on 48 cores is more work than 1.0 free on 12. A figure counts only when every candidate
    reports it: a machine that did not measure its speed must not look slower or faster than the others.
    """
    samples = [fleet.samples[machine.id] for machine in machines]
    cores = _comparable(
        [sample.cpu_count or machine.cpu_count for sample, machine in zip(samples, machines, strict=True)]
    )
    speed = _comparable([sample.build_speed for sample in samples])
    compute = [cores[index] * speed[index] for index in range(len(machines))]
    largest = max(compute)
    return {machine.id: value / largest for machine, value in zip(machines, compute, strict=True)}


def _comparable(figures: Sequence[float | None]) -> list[float]:
    if all(figure is not None and figure > 0 for figure in figures):
        return [float(figure) for figure in figures if figure is not None]
    return [1.0] * len(figures)


def _considered(request: WorkRequest, fleet: Fleet) -> list[Machine]:
    if request.pinned is not None:
        return [fleet.catalog.machine(request.pinned)]
    return sorted(fleet.catalog.machines.values(), key=lambda machine: machine.id)


def _rank(item: tuple[float, Machine], fleet: Fleet) -> tuple[float, float, float]:
    score, machine = item
    cpu_count = fleet.samples[machine.id].cpu_count or machine.cpu_count or 0
    return -score, fleet.queue(machine), -cpu_count


def _free_load(machine: Machine, sample: Sample) -> float | None:
    cpu_count = sample.cpu_count or machine.cpu_count
    return max(0, 1 - sample.load1 / cpu_count) if cpu_count and sample.load1 is not None else None


def _free_usage(machine: Machine, sample: Sample, uses_gpu: bool) -> float | None:
    cpu = None if sample.cpu_percent is None else max(0, 1 - sample.cpu_percent / 100)
    usage = _free_load(machine, sample) if cpu is None else cpu
    if not uses_gpu or sample.gpu_percent is None:
        return usage
    # A busy GPU with a free CPU has no headroom for GPU work.
    gpu = max(0, 1 - sample.gpu_percent / 100)
    return gpu if usage is None else min(gpu, usage)


def _is_paid_and_idle(machine: Machine, fleet: Fleet) -> bool:
    idle = is_idle(fleet.samples[machine.id], fleet.catalog.policy)
    return machine.is_paid and idle and not fleet.queue(machine)


def _nothing_fits(request: WorkRequest, rejected: list[Rejection]) -> str:
    if request.pinned is not None:
        return f"pinned machine {request.pinned} cannot take it: {rejected[0].reason}"
    if not rejected:
        return "the catalog has no machine"
    return f"no machine can take {request.work} now"


def _describe(machine: Machine, request: WorkRequest, fleet: Fleet) -> Choice:
    sample, kind = fleet.samples[machine.id], fleet.catalog.work_kind(request.work)
    why = "pinned" if request.pinned else "most headroom"
    idle = "; paid and idle" if _is_paid_and_idle(machine, fleet) else ""
    return Choice(
        reason=f"{why}: {_measured(sample)}, queue {fleet.queue(machine):g}{idle}",
        machine_id=machine.id,
        host=machine.gpu_host if kind.uses_gpu else machine.host,
        jobs=safe_jobs(machine, sample),
        warnings=(*environment_difference(machine, fleet.catalog.policy), *_noise(machine, request, fleet)),
    )


def _measured(sample: Sample) -> str:
    readings = (
        ("CPU", sample.cpu_percent, "%"),
        ("GPU", sample.gpu_percent, "%"),
        ("load", sample.load1, ""),
    )
    known = [f"{label} {value:g}{unit}" for label, value, unit in readings if value is not None]
    return ", ".join(known) or "only slots measured"


def _noise(machine: Machine, request: WorkRequest, fleet: Fleet) -> list[str]:
    kind = fleet.catalog.work_kind(request.work)
    neighbors = fleet.slots_used(machine, kind.uses_gpu)
    if not kind.measures_time or not neighbors:
        return []
    return [f"{neighbors:g} other job(s) on this machine now: the measured time will be noisy"]

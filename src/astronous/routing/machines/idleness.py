"""Finds paid machines that stand idle. Reports only: rerouting work or shutting a machine down is someone else's job."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from astronous.routing.machines.fleet import Fleet
from astronous.routing.machines.model import Machine, Policy, Sample
from astronous.routing.machines.selection import is_gpu_idle, is_idle

Action = Literal["reroute_work", "consider_shutdown", "send_gpu_work"]


@dataclass(frozen=True)
class Activity:
    """Since when a machine has been idle without a break. Three times are enough; no history is kept."""

    measured_at: float
    idle_since: float | None = None
    gpu_idle_since: float | None = None


@dataclass(frozen=True)
class IdleAlert:
    machine_id: str
    name: str
    action: Action
    idle_minutes: int
    estimated_cost: float | None = None
    currency: str | None = None


@dataclass(frozen=True)
class IdleReport:
    """`without_data` lists paid machines with no valid reading now: unknown is neither idle nor busy."""

    alerts: tuple[IdleAlert, ...]
    without_data: tuple[str, ...]


def track(activity: Mapping[str, Activity], fleet: Fleet) -> dict[str, Activity]:
    """Return the activity after the fleet's readings.

    An unreachable machine or a hole in the readings restarts its count. Machines that stopped reporting are dropped.
    """
    policy = fleet.catalog.policy
    # Forgetting an entry older than the gap is what restarts the count after a hole.
    tracked = {
        machine_id: item
        for machine_id, item in activity.items()
        if 0 <= fleet.now - item.measured_at <= policy.max_sample_gap_seconds
    }
    for machine_id, sample in fleet.samples.items():
        if not sample.reachable:
            tracked.pop(machine_id, None)
        elif fleet.is_fresh(sample):
            tracked[machine_id] = _advance(tracked.get(machine_id), sample, policy)
    return tracked


def report(activity: Mapping[str, Activity], fleet: Fleet, queue: Mapping[str, int] | None) -> IdleReport:
    """Return the paid machines idle for at least the configured window.

    Args:
        activity: The result of `track` for this fleet.
        fleet: The machines and their readings.
        queue: Waiting requests per kind of work; None means unknown, and then no shutdown is suggested.
    """
    alerts, without_data = [], []
    for machine in _paid_machines(fleet):
        current = activity.get(machine.id)
        if (
            current is None
            or abs(fleet.now - current.measured_at) > fleet.catalog.policy.max_sample_age_seconds
        ):
            without_data.append(machine.id)
        elif alert := _alert(machine, current, fleet, queue):
            alerts.append(alert)
    return IdleReport(tuple(alerts), tuple(without_data))


def _advance(previous: Activity | None, sample: Sample, policy: Policy) -> Activity:
    measured_at = sample.measured_at or 0
    if previous and measured_at <= previous.measured_at:
        return previous
    idle_since = previous.idle_since if previous else None
    gpu_idle_since = previous.gpu_idle_since if previous else None
    return Activity(
        measured_at,
        (idle_since or measured_at) if is_idle(sample, policy) else None,
        (gpu_idle_since or measured_at) if is_gpu_idle(sample, policy) else None,
    )


def _paid_machines(fleet: Fleet) -> list[Machine]:
    # A machine someone started and forgot to list is the one most likely to be wasting money.
    unlisted = [Machine(id=machine_id, host=machine_id, paid=True) for machine_id in fleet.unlisted]
    listed = [machine for machine in fleet.catalog.machines.values() if machine.is_paid]
    return sorted(listed + unlisted, key=lambda machine: machine.id)


def _alert(
    machine: Machine, activity: Activity, fleet: Fleet, queue: Mapping[str, int] | None
) -> IdleAlert | None:
    window, name = fleet.catalog.policy.idle_window_minutes, machine.name or machine.id
    minutes = _minutes(activity.idle_since, activity)
    if minutes is not None and minutes >= window:
        action: Action = "consider_shutdown" if _has_nothing_queued(machine, fleet, queue) else "reroute_work"
        cost = None if machine.hourly_cost is None else round(machine.hourly_cost * minutes / 60, 2)
        return IdleAlert(machine.id, name, action, minutes, cost, machine.currency)
    minutes = _minutes(activity.gpu_idle_since, activity)
    if minutes is not None and minutes >= window:
        return IdleAlert(machine.id, name, "send_gpu_work", minutes)
    return None


def _minutes(since: float | None, activity: Activity) -> int | None:
    return None if since is None else round((activity.measured_at - since) / 60)


def _has_nothing_queued(machine: Machine, fleet: Fleet, queue: Mapping[str, int] | None) -> bool:
    if queue is None or any(sample.queue for sample in fleet.samples.values()):
        return False
    return not any(queue.get(work) for work in machine.work or fleet.catalog.work_kinds)

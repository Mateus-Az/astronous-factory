"""Lists what is not finished, oldest first, and says what each request waits for. Decides nothing."""

from collections.abc import Mapping, Set
from dataclasses import dataclass
from enum import StrEnum

from astronous.engine.state.executions import running_roles
from astronous.engine.state.model import ExecutionStatus, Facts, Request
from astronous.engine.state.settings import Settings


class Situation(StrEnum):
    RUNNING = "running"
    WAITING_FOR_PERSON = "waiting_for_person"
    BLOCKED = "blocked"
    BROKEN_DEPENDENCY = "broken_dependency"
    """The dependency will never be merged; a person has to decide."""
    RETRY_LATER = "retry_later"
    READY = "ready"
    NO_SLOT = "no_slot"


@dataclass(frozen=True)
class Blocker:
    situation: Situation
    reason: str


@dataclass(frozen=True)
class QueueItem:
    id: str
    stage: str
    situation: Situation
    reason: str
    waiting_s: float


@dataclass(frozen=True)
class Dependencies:
    """What is known about the requests others depend on, by id."""

    requests: Mapping[str, Request]
    unreadable: Set[str] = frozenset()


def find_blocker(settings: Settings, request: Request, dependencies: Dependencies) -> Blocker | None:
    """Return what keeps a queued request from starting; a dependency that cannot end comes first."""
    if request.stage != settings.roles.initial:
        return None
    blockers = [_blocker(settings, name, dependencies) for name in request.depends_on]
    found = [blocker for blocker in blockers if blocker]
    broken = [blocker for blocker in found if blocker.situation == Situation.BROKEN_DEPENDENCY]
    return next(iter(broken + found), None)


def list_queue(
    settings: Settings, requests: Mapping[str, Request], dependencies: Dependencies, facts: Facts
) -> list[QueueItem]:
    """Describe every open request. Ready ones fill the free slots by age; the rest show `no_slot`."""
    waiting = [request for request in requests.values() if request.stage not in settings.roles.terminal]
    busy = sum(bool(running_roles(request, facts.alive)) for request in waiting)
    free = settings.max_parallel - busy
    items = []
    for request in sorted(waiting, key=lambda request: (request.since, request.id)):
        situation, reason = _hold(settings, request, dependencies, facts) or (Situation.READY, request.reason)
        if situation == Situation.READY:
            if free <= 0:
                situation, reason = Situation.NO_SLOT, f"all {settings.max_parallel} slots are taken"
            free -= 1
        items.append(QueueItem(request.id, request.stage, situation, reason, facts.now - request.since))
    return items


def _hold(
    settings: Settings, request: Request, dependencies: Dependencies, facts: Facts
) -> tuple[Situation, str] | None:
    """Return why a request cannot act now, or None."""
    running = running_roles(request, facts.alive)
    if running:
        return Situation.RUNNING, ", ".join(running)
    if settings.stages[request.stage].waits_for_person:
        return Situation.WAITING_FOR_PERSON, request.reason
    blocker = find_blocker(settings, request, dependencies)
    if blocker:
        return blocker.situation, blocker.reason
    failed = [item for item in request.executions.values() if item.status == ExecutionStatus.FAILED]
    latest = max(failed, key=lambda item: (item.retry_after, item.role), default=None)
    # A wait longer than the longest one was set before the clock went back.
    if latest and facts.now < latest.retry_after <= facts.now + settings.retry_delay_max_s:
        wait = round(latest.retry_after - facts.now)
        return Situation.RETRY_LATER, f"machine failure in {latest.role}: {latest.reason}; retry in {wait} s"
    return None


def _blocker(settings: Settings, name: str, dependencies: Dependencies) -> Blocker | None:
    if name in dependencies.unreadable:
        return Blocker(Situation.BLOCKED, f"the record of {name} is unreadable")
    dependency = dependencies.requests.get(name)
    if not dependency:
        return Blocker(Situation.BROKEN_DEPENDENCY, f"{name} does not exist")
    if dependency.stage == settings.roles.cancelled:
        return Blocker(Situation.BROKEN_DEPENDENCY, f"{name} was cancelled: {dependency.reason}")
    if dependency.stage != settings.roles.done:
        return Blocker(Situation.BLOCKED, f"waits for {name} ({dependency.stage})")
    return None

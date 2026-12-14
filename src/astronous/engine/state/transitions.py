"""Every change of stage, as pure functions: the same request and facts always give the same result.

Nothing here reads a file, a clock, a process or Git; `tracker` collects the facts and stores the outcome.
"""

from dataclasses import dataclass, replace

from astronous.common.errors import StateError
from astronous.engine.state.evidence import Evidence, require_accepted_verdict, require_current
from astronous.engine.state.executions import (
    FILE_CLOCK_LAG_S,
    Failure,
    record_failure,
    running_roles,
    unfinished_roles,
)
from astronous.engine.state.model import Facts, Move, Request
from astronous.engine.state.settings import Settings


class StaleOrderError(StateError):
    """Somebody else changed the request after the move was decided."""


@dataclass(frozen=True)
class Order:
    """A move somebody asks for."""

    to: str
    reason: str = ""
    evidence: tuple[Evidence, ...] = ()
    entry: int | None = None
    """The stay it was decided in, counted from 1; None when a person asks for the move."""
    commit: str | None = None
    """The commit it was decided about; None when a person asks for the move."""


def transition(settings: Settings, request: Request, order: Order, facts: Facts) -> Request:
    """Return the request after the move.

    Raises:
        StaleOrderError: The request is no longer in the stay, or at the commit, the order is about.
        StateError: The move is not allowed, lacks proof, or an execution may still change its result.
    """
    _require_unchanged(request, order, facts)
    if request.stage in settings.roles.terminal:
        raise StateError(f"{request.id} already ended in {request.stage}")
    if order.to == settings.roles.done:
        return _close_by_hand(settings, request, order, facts)
    _require_allowed(settings, request, order)
    _require_quiet(settings, request, order, facts)
    _require_ready(settings, request, order, facts)
    _require_proof(settings, request, order)
    if settings.stages[request.stage].waits_for_person:
        request = replace(request, reworks=0)
    return enter(settings, request, order, facts.now)


def follow_git(settings: Settings, request: Request, facts: Facts) -> Request:
    """Apply the one move Git may force: close merged work, or check a new commit again."""
    if request.stage in settings.roles.terminal:
        return request
    if request.branch.merged:
        if has_open_work(settings, request):
            return request
        return enter(settings, request, Order(settings.roles.done, request.branch.merge_reason), facts.now)
    if facts.commit_changed and settings.stages[request.stage].bound_to_commit:
        order = Order(settings.roles.verification, "new commit after the check; earlier verdicts are void")
        return enter(settings, request, order, facts.now)
    return request


def fail_execution(settings: Settings, request: Request, failure: Failure, facts: Facts) -> Request:
    """Record a machine failure; too many in a row for one role call a person."""
    request = record_failure(settings, request, failure, facts)
    failures = request.executions[failure.role].infrastructure_failures
    if failures < settings.max_infrastructure_failures:
        return request
    reason = f"{failures} machine failure(s) in a row in {failure.role}: {failure.reason}"
    return enter(settings, request, Order(settings.roles.escalation, reason), facts.now)


def has_open_work(settings: Settings, request: Request) -> bool:
    """Tell whether this round still owes work, even when every commit so far is merged.

    A batch may take part of what is still being built, and a returned version may already be in the base.
    """
    if request.stage == settings.roles.rework:
        return True
    returned = request.round > 1 and not request.executions
    return settings.stages[request.stage].before_delivery and (returned or bool(unfinished_roles(request)))


def enter(settings: Settings, request: Request, order: Order, now: float) -> Request:
    """Enter a stage without asking whether the move is allowed; the rework limit still applies."""
    order = _limit_reworks(settings, request, order)
    roles = settings.roles
    new_round = request.stage in (roles.rework, roles.escalation) and (
        settings.stages[order.to].before_delivery
    )
    # A returned version may still be merged later, by a batch on its way; it must not pass for the fix.
    if order.to == roles.rework or (new_round and not request.branch.ahead):
        request = _restart_round(request)
    move = Move(request.stage, order.to, now, order.reason, request.branch.commit)
    return replace(
        request,
        stage=order.to,
        since=now,
        evidence_after=now - FILE_CLOCK_LAG_S,
        reason=order.reason,
        round=request.round + new_round,
        reworks=request.reworks + (order.to == roles.rework),
        executions={},
        history=(*request.history, move),
    )


def _limit_reworks(settings: Settings, request: Request, order: Order) -> Order:
    if order.to != settings.roles.rework or request.reworks < settings.max_reworks:
        return order
    reason = f"returned {request.reworks} time(s) without passing: {order.reason}"
    return Order(settings.roles.escalation, reason)


def _restart_round(request: Request) -> Request:
    """Move the start of the round, so that what exists now does not prove the next round."""
    branch = request.branch
    if not branch.commit:
        return request
    reason = "no commit since the round started"
    branch = replace(branch, start_commit=branch.commit, work_commit="", merged=False, merge_reason=reason)
    return replace(request, branch=branch)


def _close_by_hand(settings: Settings, request: Request, order: Order, facts: Facts) -> Request:
    if not request.branch.merged:
        raise StateError(
            f"{request.id} is not merged: {request.branch.merge_reason}. "
            f"To close it without merging, move it to {settings.roles.cancelled} with a reason"
        )
    if has_open_work(settings, request):
        raise StateError(f"{request.id}: the branch is merged, but the work of this round is not finished")
    reason = order.reason or request.branch.merge_reason
    return enter(settings, request, Order(order.to, reason), facts.now)


def _require_unchanged(request: Request, order: Order, facts: Facts) -> None:
    if order.entry is not None and order.entry != len(request.history) + 1:
        raise StaleOrderError(f"{request.id} changed stage after this move was decided")
    # A commit seen only now is no reason to hold a cancellation; the rules below judge it.
    if order.commit is not None and order.commit != request.branch.commit and not facts.commit_changed:
        raise StaleOrderError(f"{request.id} changed commit after this move was decided")


def _require_allowed(settings: Settings, request: Request, order: Order) -> None:
    allowed = settings.stages[request.stage].next
    if order.to not in allowed:
        raise StateError(
            f"{request.stage} -> {order.to} is not allowed; from {request.stage} a request goes to "
            f"{', '.join(allowed)}, or to {settings.roles.done} with proof from Git"
        )
    if order.to in (settings.roles.rework, settings.roles.cancelled) and not order.reason:
        raise StateError(f"a move to {order.to} needs a reason")


def _require_quiet(settings: Settings, request: Request, order: Order, facts: Facts) -> None:
    if order.to in (settings.roles.escalation, settings.roles.cancelled):
        return
    running = running_roles(request, facts.alive)
    if running:
        raise StateError(f"{request.id}: {', '.join(running)} is still running and may change its result")


def _require_ready(settings: Settings, request: Request, order: Order, facts: Facts) -> None:
    starts = order.to not in (settings.roles.cancelled, settings.roles.escalation)
    if request.stage == settings.roles.initial and starts and facts.blocker:
        raise StateError(f"{request.id} is blocked: {facts.blocker}")
    source, target = settings.stages[request.stage], settings.stages[order.to]
    if facts.commit_changed and source.bound_to_commit and target.bound_to_commit:
        raise StateError(
            f"{request.id}: the branch has a new commit; reconcile to send it back to "
            f"{settings.roles.verification}"
        )


def _require_proof(settings: Settings, request: Request, order: Order) -> None:
    for evidence in order.evidence:
        require_current(evidence, request)
    if order.to not in settings.stages[request.stage].verdict_for:
        return
    if not order.evidence:
        raise StateError(f"{request.stage} -> {order.to} needs evidence")
    unfinished = unfinished_roles(request)
    if unfinished:
        raise StateError(f"{request.id}: {', '.join(unfinished)} did not finish; run it again")
    for evidence in order.evidence:
        require_accepted_verdict(settings, request, evidence, order.reason)

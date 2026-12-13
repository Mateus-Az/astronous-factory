"""Turns one rule whose conditions hold into actions, or into the reason why nothing can be ordered yet.

Pure. Which rule applies is chosen in `decide`.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from astronous.engine.actions import PLACED, RETRIED, Action, ActionKind
from astronous.engine.facts import Fact, FactStatus, JsonValue, Operator, evaluate
from astronous.engine.flow import Rule
from astronous.engine.orders import Blocked, Exhausted, Job, Order, Step, build_action, next_try
from astronous.engine.places import find_place
from astronous.engine.situation import Situation
from astronous.engine.subjects import Work

_LEASE = Rule("lease")


def apply_rule(situation: Situation, rule: Rule) -> Step | None:
    """Return what a true rule orders; None when it has nothing to act on and the next rule must be tried."""
    if rule.do is None or (rule.to and _reworks_spent(situation, rule.to)):
        return move(situation, rule)
    if rule.do is ActionKind.STOP_WORK:
        found = [work for work in situation.subject.open_work if work.slot.split(":")[1] == rule.job]
        return stop(situation, rule, found) if found else None
    if rule.do not in RETRIED:
        return _order_once(situation, rule, rule.do)
    if not rule.each:
        return _order_job(situation, rule, f"{rule.do}:{rule.job}")
    return _order_items(situation, rule)


def _order_items(situation: Situation, rule: Rule) -> Step | None:
    """Do the job once per item; None when there is no item."""
    fact = situation.read(rule.each)
    if fact.status is FactStatus.UNKNOWN:
        return Blocked(f"{rule.each} is unknown: {fact.reason}")
    items = situation.items(rule.each)
    if not items:
        return None
    situation.sort_items(rule.each)
    planned = dict(situation.capacity.planned)
    step = _join([_order_job(situation, rule, f"{rule.do}:{rule.job}:{item}") for item in items])
    if isinstance(step, Exhausted):
        # The orders of the others are dropped with it, so the places they took are free again.
        situation.capacity.planned = planned
    return step


def _reworks_spent(situation: Situation, target: str) -> bool:
    return (
        target == situation.subject_flow.rework and situation.subject.reworks >= situation.flow.limits.reworks
    )


def move(situation: Situation, rule: Rule, reason: str = "") -> Step:
    """Leave the stage. Open work ends first, so it cannot write a result for a stage already left."""
    subject, subject_flow = situation.subject, situation.subject_flow
    target, reason = rule.to, reason or situation.explain(rule)
    if _reworks_spent(situation, target):
        target = subject_flow.escalation
        reason = f"returned {subject.reworks} time(s) without passing: {reason}"
    if subject.open_work:
        return stop(situation, rule, subject.open_work, reason)
    if rule.returned and situation.read(rule.returned).status is FactStatus.UNKNOWN:
        return Blocked(f"{rule.returned} is unknown: {situation.read(rule.returned).reason}")
    job = Job(f"{ActionKind.MOVE}:{target}", subject.entry, "-")
    turn = next_try(situation, job)
    if not isinstance(turn, int):
        return turn
    arguments = {
        "commit": subject.commit,
        "facts": situation.evidence(rule),
        **_members(situation, rule, target),
    }
    order = Order(ActionKind.MOVE, job.key(situation, turn), reason, target, arguments)
    return (build_action(situation, rule, order),)


def stop(situation: Situation, rule: Rule, found: Sequence[Work], reason: str = "") -> Step:
    """Ask the workers to stop, once each. A merge is never interrupted: half of one cannot be told apart."""
    names = ", ".join(sorted(work.slot for work in found))
    ends = [_lease_end(situation, work) for work in found if work.lease_until]
    waiting = Blocked(f"waiting for {names} to end", min(ends, default=0.0))
    if any(work.slot.startswith(f"{ActionKind.MERGE}:") for work in found):
        return waiting
    order = Order(ActionKind.STOP_WORK, "", reason or situation.explain(rule))
    return _order_for_each(situation, rule, found, order) or waiting


def close_lost(situation: Situation) -> tuple[Action, ...]:
    """End the work whose worker stopped renewing. Only after this may another one start."""
    lost = [
        work
        for work in situation.subject.open_work
        if work.lease_until and _lease_end(situation, work) <= situation.now
    ]
    order = Order(ActionKind.CLOSE_WORK, "", "the worker did not renew its lease")
    return _order_for_each(situation, _LEASE, lost, order)


def _order_for_each(
    situation: Situation, rule: Rule, found: Iterable[Work], order: Order
) -> tuple[Action, ...]:
    """Give the same order about each work, except where it was already given."""
    actions = []
    for work in sorted(found, key=lambda work: work.key):
        key = Job(f"{order.kind}:{work.slot}", work.entry, work.basis).key(situation, work.number)
        if key not in situation.subject.issued:
            one = replace(order, key=key, arguments={"work": work.key})
            actions.append(build_action(situation, rule, one))
    return tuple(actions)


def _order_once(situation: Situation, rule: Rule, kind: ActionKind) -> Step:
    """Order an action that must not repeat during the same stay and about the same thing."""
    subject = situation.subject
    job = Job(f"{kind}:{rule.job}", subject.entry, situation.basis(rule))
    key, reason = job.key(situation, 1), situation.explain(rule)
    if key in subject.issued:
        return Blocked(f"{job.slot} was already sent: {reason}")
    arguments: dict[str, JsonValue] = {"job": rule.job, "commit": subject.commit}
    arguments["facts"] = situation.evidence(rule)
    if kind is ActionKind.ASK_PERSON:
        arguments["people"] = list(situation.flow.people[rule.job])
        awaited = [condition.fact for condition in rule.when if condition.operator is Operator.ABSENT]
        arguments["choices"] = [value for name in awaited for value in _useful_answers(situation, name)]
    return (build_action(situation, rule, Order(kind, key, reason, arguments=arguments)),)


def _useful_answers(situation: Situation, name: str) -> list[JsonValue]:
    """Return the answers that lead somewhere.

    One that no rule of the stage reads, or whose every rule also waits for something false, would close the question
    and leave the subject where it is.
    """
    useful: list[JsonValue] = []
    for value in situation.flow.facts[name].values:
        others = [
            replace(rule, when=tuple(condition for condition in rule.when if condition.fact != name))
            for rule in situation.stage.rules
            if any(condition.fact == name and evaluate(condition, Fact(value)) for condition in rule.when)
        ]
        if any(situation.holds(rule) is not False for rule in others):
            useful.append(value)
    return useful


def _order_job(situation: Situation, rule: Rule, slot: str) -> Step:
    subject = situation.subject
    # Work that starts with a move belongs to the stay it opens, where the next stage looks for it.
    job = Job(slot, subject.entry + bool(rule.to), situation.basis(rule))
    running = [work for work in subject.open_work if work.slot == slot]
    if running and Job(slot, running[0].entry, running[0].basis) != job:
        return stop(situation, rule, running)
    if running:
        end = _lease_end(situation, running[0]) if running[0].lease_until else 0.0
        return Blocked(f"{slot} is running", end)
    turn = next_try(situation, job)
    if not isinstance(turn, int):
        return turn
    tries = job.ended_tries(situation)
    kind, name, item = (*slot.split(":", 2), "")[:3]
    arguments: dict[str, JsonValue] = {
        "job": name,
        "item": item,
        "commit": subject.commit,
        "session": next((work.session for work in tries if work.session), ""),
        "facts": situation.evidence(rule),
    }
    note: JsonValue = ""
    if kind in PLACED:
        place = find_place(situation, rule, tries)
        if isinstance(place, Blocked):
            return place
        arguments |= place
        offer = place["offer"]
        note = offer.get("note", "") if isinstance(offer, Mapping) else ""
    key, reason = job.key(situation, turn), "; ".join(filter(None, (situation.explain(rule), str(note))))
    return (build_action(situation, rule, Order(ActionKind(kind), key, reason, rule.to, arguments)),)


def _members(situation: Situation, rule: Rule, target: str) -> dict[str, JsonValue]:
    """Tell where the members of a batch go: with it, or back to rework for the ones it names."""
    members_at = situation.subject_flow.stages[target].members_at
    if not members_at:
        return {}
    return {
        "members_to": members_at,
        "returned": list(situation.items(rule.returned)) if rule.returned else [],
        "returned_to": situation.flow.subjects["request"].rework,
    }


def _lease_end(situation: Situation, work: Work) -> float:
    return work.lease_until + situation.flow.limits.lease_grace


def _join(steps: Sequence[Step]) -> Step:
    """Combine the steps of one rule: exhausted wins, then every order, then the earliest wait."""
    for step in steps:
        if isinstance(step, Exhausted):
            return step
    actions = tuple(action for step in steps if isinstance(step, tuple) for action in step)
    if actions:
        return actions
    blocked = [step for step in steps if isinstance(step, Blocked)]
    times = [step.check_at for step in blocked if step.check_at]
    wake_on = tuple(sorted({key for step in blocked for key in step.wake_on}))
    return Blocked("; ".join(step.reason for step in blocked), min(times, default=0.0), wake_on)

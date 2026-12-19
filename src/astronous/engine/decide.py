"""Decides the next step of every subject from the flow, the state and the facts.

Pure: no file, network, process, clock, randomness or environment, so any decision can be replayed. The input is
sorted first, so the order in which it arrives changes nothing.
"""

from collections.abc import Mapping
from dataclasses import replace

from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import LIMIT, Fact, FactStatus
from astronous.engine.flow import ALERT, WATCHING, Flow, Rule
from astronous.engine.orders import Blocked, Exhausted, Job, Order, Step, build_action
from astronous.engine.situation import Capacity, Situation, applicable_rules, subject_facts
from astronous.engine.steps import apply_rule, close_lost, move, stop
from astronous.engine.subjects import State

DECISION_VERSION = "2"
"""Raise it when the same input may give another answer, so that a replay can tell why it differs."""

_EXHAUSTED = Rule("exhausted")
_STRAY = Rule("earlier_stay")
_ALERT_SLOT = f"{ActionKind.ALERT}:{_EXHAUSTED.id}"


def decide(flow: Flow, state: State, facts: Mapping[str, Fact], now: float) -> list[Action]:
    """Return the actions for the subjects in `state`; each one gets at least one, a `wait` if nothing else.

    Args:
        flow: A flow that passed `check_flow`.
        state: The subjects due now, and what the open work of all subjects reserves.
        facts: What was collected for `required_facts`, and the limits behind its offers. A missing key counts as unknown.
        now: Seconds since the epoch.
    """
    capacity = Capacity(flow.facts[LIMIT], state.reserved, facts, now)
    actions: list[Action] = []
    for subject in sorted(state.subjects, key=lambda subject: subject.order):
        situation = Situation(flow, subject, facts, now, capacity)
        is_watched = subject.stage == WATCHING
        actions += _decide_watched(situation) if is_watched else _decide_staged(situation)
    return actions


def _decide_staged(situation: Situation) -> tuple[Action, ...]:
    rule, step = _choose(situation)
    wake_on = step.wake_on if isinstance(step, Blocked) else ()
    if isinstance(step, Blocked) and 0 < _deadline(situation) <= situation.now:
        step = Exhausted(f"more than {situation.stage.deadline:g} s in {situation.stage.name}: {step.reason}")
    if isinstance(step, Exhausted):
        step = _exhaust(situation, step)
    notices = _due_notices(situation)
    if isinstance(step, Blocked):
        if wake_on and not step.wake_on:
            step = replace(step, wake_on=wake_on)
        return (*notices, _wait(situation, rule, step))
    return (*step, *notices)


def _decide_watched(situation: Situation) -> tuple[Action, ...]:
    """Apply every true rule: something watched has no stage, so one rule does not exclude another."""
    actions = list(close_lost(situation))
    blocked = []
    for rule in situation.stage.rules:
        step = apply_rule(situation, rule) if situation.holds(rule) else None
        if isinstance(step, Exhausted):
            once = Job(f"{_ALERT_SLOT}:{rule.id}", situation.subject.entry, situation.basis(rule))
            step = _alert(situation, step.reason, once)
        if isinstance(step, Blocked):
            blocked.append(step)
        elif step:
            actions += step
    if actions:
        return tuple(actions)
    reason = "; ".join(step.reason for step in blocked) or "nothing to report"
    times = [step.check_at for step in blocked if step.check_at]
    return (_wait(situation, Rule(WATCHING), Blocked(reason, min(times, default=0.0))),)


def _choose(situation: Situation) -> tuple[Rule, Step]:
    """Return the first rule that has something to say, with what it says."""
    subject, stage = situation.subject, situation.stage
    lost = close_lost(situation)
    if lost:
        return _STRAY, lost
    stray = [work for work in subject.open_work if work.entry < subject.entry]
    if stray:
        return _STRAY, stop(situation, _STRAY, stray, "it belongs to a stage already left")
    if _moved_too_often(situation):
        rule = Rule("moves_without_person", to=situation.subject_flow.escalation)
        return rule, move(situation, rule, f"moved {subject.moves} times without a person")
    own = stage.rules
    for rule in applicable_rules(situation.subject_flow, stage):
        answer = situation.holds(rule)
        # An unknown `always` fact must not hold a subject that can go on without it.
        if answer is None and rule in own:
            return rule, _wait_for_unknown(situation, rule)
        step = apply_rule(situation, rule) if answer else None
        if step is not None:
            return rule, step
    if stage.follows:
        return Rule("follows"), Blocked(f"moves together with its {stage.follows}")
    return Rule("none"), _wait_for_nothing(situation)


def _wait_for_nothing(situation: Situation) -> Blocked:
    """Explain why no rule of the stage fired, naming the unmet facts of the closest rule."""
    stage = situation.stage
    if stage.ended:
        return Blocked(f"no rule of {stage.name} applies yet")
    if not stage.rules:
        return Blocked(f"waiting in {stage.name} for another subject to pick it up")
    scored = [
        (len(rule.when) - len(unmet), len(unmet), index, unmet)
        for index, rule in enumerate(stage.rules)
        if rule.when and (unmet := situation.unmet(rule))
    ]
    best = [entry for entry in scored if entry[0] > 0] or (scored if len(stage.rules) == 1 else [])
    if best:
        _, _, _, unmet = min(best, key=lambda entry: (-entry[0], entry[1], entry[2]))
        return Blocked(f"waiting in {stage.name}: {'; '.join(unmet)}")
    return Blocked(f"no rule of {stage.name} applies yet")


def _moved_too_often(situation: Situation) -> bool:
    subject, stage, subject_flow = situation.subject, situation.stage, situation.subject_flow
    closed = stage.ended or stage.landed or stage.follows
    exempt = closed or stage.name in (subject_flow.escalation, subject_flow.rework)
    return not exempt and subject.moves >= situation.flow.limits.moves_without_person


def _wait_for_unknown(situation: Situation, rule: Rule) -> Blocked:
    facts = {condition.fact: situation.read(condition.fact) for condition in rule.when}
    missing = [
        f"{name} is unknown: {fact.reason}"
        for name, fact in facts.items()
        if fact.status is FactStatus.UNKNOWN
    ]
    return Blocked("; ".join(missing), situation.now + situation.flow.limits.retry_first)


def _exhaust(situation: Situation, exhausted: Exhausted) -> tuple[Action, ...] | Blocked:
    target, once = situation.stage.on_exhausted, Job(_ALERT_SLOT, situation.subject.entry, "-")
    if exhausted.alert_only or target in ("", ALERT):
        return _alert(situation, exhausted.reason, once)
    step = move(situation, Rule(_EXHAUSTED.id, to=target), exhausted.reason)
    is_late = 0 < _last_call(situation) <= situation.now
    if isinstance(step, Exhausted) or (isinstance(step, Blocked) and is_late):
        return _alert(situation, step.reason, once)
    return step


def _alert(situation: Situation, reason: str, once: Job) -> tuple[Action, ...] | Blocked:
    """Tell a person, once per stay or per episode; the subject stays where it is."""
    key = once.key(situation, 1)
    if key in situation.subject.issued:
        return Blocked(f"a person was told: {reason}")
    return (build_action(situation, _EXHAUSTED, Order(ActionKind.ALERT, key, reason)),)


def _due_notices(situation: Situation) -> tuple[Action, ...]:
    actions: tuple[Action, ...] = ()
    for notice in situation.stage.notices:
        if situation.now >= situation.subject.since + notice.after and situation.holds(notice):
            step = apply_rule(situation, notice)
            actions += step if isinstance(step, tuple) else ()
    return actions


def _deadline(situation: Situation) -> float:
    return situation.subject.since + situation.stage.deadline if situation.stage.deadline else 0.0


def _last_call(situation: Situation) -> float:
    """Return when work that was asked to stop at the deadline must be gone, or a person is told."""
    deadline = _deadline(situation)
    return deadline + situation.flow.limits.lease_grace if deadline else 0.0


def _wait(situation: Situation, rule: Rule, blocked: Blocked) -> Action:
    """Say why nothing happens, when to look again and which changes are worth looking sooner."""
    subject = situation.subject
    order = Order(ActionKind.WAIT, f"{subject.key}/{ActionKind.WAIT}", blocked.reason)
    action = build_action(situation, rule, order)
    facts = subject_facts(situation.flow, subject)
    wake_on = tuple(sorted({*facts, *blocked.wake_on}))
    return replace(action, check_at=_next_check(situation, blocked), wake_on=wake_on)


def _next_check(situation: Situation, blocked: Blocked) -> float:
    stage, now = situation.stage, situation.now
    if stage.ended and not blocked.check_at:
        return 0.0
    times = [blocked.check_at, _deadline(situation), _last_call(situation)]
    times.append(now + situation.flow.limits.recheck)
    times += [situation.subject.since + notice.after for notice in stage.notices]
    return min(time for time in times if time > now)

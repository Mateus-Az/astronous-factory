"""Refuses a flow that contradicts itself, before it can act on anything. Reads no file and decides no step."""

from collections.abc import Iterator, Mapping
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.engine.actions import PLACED, RETRIED, ActionKind
from astronous.engine.facts import (
    LIMIT,
    OFFERS,
    Binding,
    Condition,
    FactDefinition,
    Operator,
    ValueType,
    has_valid_value,
)
from astronous.engine.flow import ALERT, WATCHING, Flow, Rule, Stage, SubjectFlow
from astronous.engine.flow_graph import endless, targets, unreachable
from astronous.engine.flow_parser import parse_flow
from astronous.engine.state.settings import Settings

_BOUND_COLLECTORS = frozenset({"job", "verdicts", "answers", "delivery"})
"""What they report is about one commit, round or stay; unbound, an old approval would count for new work."""
_DECLARABLE = frozenset(ActionKind) - {ActionKind.MOVE, ActionKind.CLOSE_WORK, ActionKind.WAIT}
_NOTICE_KINDS = frozenset({ActionKind.NOTIFY, ActionKind.ALERT, ActionKind.ASK_PERSON})
_WATCH_KINDS = _NOTICE_KINDS | {ActionKind.CREATE_BATCH, ActionKind.CLEAN_UP}
_APPROVAL = Condition("approval.answer", Operator.EQUAL, "approve")


def load_flow(path: Path) -> Flow:
    """Read and check a flow file.

    Raises:
        ConfigError: The file does not exist or the flow is not valid; the message names the stage and the rule.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ConfigError(f"{path} does not exist; copy the packaged default flow or fix the path") from error
    flow = parse_flow(source)
    check_flow(flow)
    return flow


def check_flow(flow: Flow) -> None:
    """Raise `ConfigError` for the first contradiction found."""
    _check_facts(flow)
    for name in ("subjects_per_cycle", "moves_without_person", "attempts", "retry_first", "recheck"):
        _refuse_if(not getattr(flow.limits, name), f"limits.{name}", "must be more than 0")
    seen: set[str] = set()
    for where, rule in _all_rules(flow):
        _refuse_if(not rule.id, where, "every rule needs an id")
        _refuse_if(rule.id in seen, where, f"rule id {rule.id} is used twice")
        seen.add(rule.id)
        _check_rule(flow, rule, where)
    for subject in flow.subjects.values():
        if WATCHING in subject.stages:
            _check_watch(flow, subject)
        else:
            _check_stages(flow, subject)
            _check_graph(flow, subject)
            _check_escalation(flow, subject)


def check_moves(flow: Flow, settings: Settings) -> None:
    """Compare the flow of requests with the moves the request state allows.

    Raises:
        ConfigError: The flow orders a move that `state` would refuse every time.
    """
    subject = flow.subjects["request"]
    for stage in subject.stages.values():
        _refuse_if(stage.name not in settings.stages, f"request.{stage.name}", "not a stage of state.yaml")
        for target, cause in sorted(targets(subject, stage)):
            if target != settings.roles.done and not _is_allowed(settings, stage.name, target):
                where = f"request.{stage.name} ({cause})"
                raise ConfigError(f"{where}: add {target} to stages.{stage.name}.next in state.yaml")


def _is_allowed(settings: Settings, source: str, target: str) -> bool:
    stage = settings.stages[source]
    follows_git = stage.bound_to_commit and target == settings.roles.verification
    return target in stage.next or follows_git


def _refuse_if(defect: bool, where: str, message: str) -> None:
    if defect:
        raise ConfigError(f"flow {where}: {message}")


def _all_rules(flow: Flow) -> Iterator[tuple[str, Rule]]:
    for kind, subject in flow.subjects.items():
        yield from ((f"{kind}.always.{rule.id}", rule) for rule in subject.always)
        for stage in subject.stages.values():
            rules = (*stage.rules, *stage.notices)
            yield from ((f"{kind}.{stage.name}.{rule.id}", rule) for rule in rules)


def _check_facts(flow: Flow) -> None:
    for name, kind in ((OFFERS, ValueType.LIST), (LIMIT, ValueType.NUMBER)):
        definition = flow.facts.get(name)
        _refuse_if(definition is None or definition.type is not kind, f"facts.{name}", f"must be a {kind}")
    for name, fact in flow.facts.items():
        unbound = fact.collector in _BOUND_COLLECTORS and fact.bound is None
        _refuse_if(
            unbound, f"facts.{name}", "bind it to a commit, round or entry, or an old answer would count"
        )


def _check_rule(flow: Flow, rule: Rule, where: str) -> None:
    _refuse_if(not rule.to and rule.do is None, where, "needs `to`, `do` or both")
    for condition in rule.when:
        _check_condition(flow.facts, condition, where)
    for name in filter(None, (rule.each, rule.returned)):
        definition = flow.facts.get(name)
        _refuse_if(
            definition is None or definition.type is not ValueType.LIST, where, f"{name} is not a list fact"
        )
    if rule.do is None:
        return
    _refuse_if(
        rule.do not in _DECLARABLE, where, f"a rule cannot order {rule.do}; the engine does it by itself"
    )
    _refuse_if(not rule.job, where, f"{rule.do} needs `job`")
    _refuse_if(bool(rule.each) and rule.do not in RETRIED, where, f"{rule.do} happens once; remove `each`")
    _refuse_if(bool(rule.to) and rule.do not in PLACED, where, f"{rule.do} cannot be combined with `to`")
    if rule.do is ActionKind.ASK_PERSON:
        _refuse_if(not flow.people.get(rule.job), where, f"nobody is listed in people.{rule.job}")
    if rule.do is ActionKind.MERGE:
        _check_approval(flow, rule, where)


def _check_approval(flow: Flow, rule: Rule, where: str) -> None:
    fact = flow.facts.get(_APPROVAL.fact)
    proven = fact is not None and fact.collector == "answers" and fact.bound is Binding.COMMIT
    _refuse_if(
        _APPROVAL not in rule.when or not proven,
        where,
        "merge needs [approval.answer, ==, approve], a fact from `answers` bound to the commit",
    )


def _check_condition(facts: Mapping[str, FactDefinition], condition: Condition, where: str) -> None:
    definition = facts.get(condition.fact)
    if definition is None:
        raise ConfigError(f"flow {where}: {condition.fact} is not declared in facts")
    if condition.operator is Operator.ABSENT:
        return
    literals = condition.literal if condition.operator is Operator.IN else [condition.literal]
    ordered = condition.operator in (Operator.LESS, Operator.GREATER)
    valid = isinstance(literals, list) and all(has_valid_value(definition, literal) for literal in literals)
    _refuse_if(not valid, where, f"{condition.literal!r} is not a possible value of {condition.fact}")
    _refuse_if(
        ordered and definition.type is not ValueType.NUMBER, where, f"{condition.fact} is not a number"
    )


def _check_watch(flow: Flow, subject: SubjectFlow) -> None:
    for rule in subject.stages[WATCHING].rules:
        where = f"watch.{subject.kind}.{rule.id}"
        _refuse_if(
            bool(rule.to) or rule.do not in _WATCH_KINDS, where, "something watched has no stage and no job"
        )
        bound = any(flow.facts[condition.fact].bound is Binding.EPISODE for condition in rule.when)
        _refuse_if(
            not bound, where, "read a fact bound to an episode, or the action would happen only once ever"
        )


def _check_stages(flow: Flow, subject: SubjectFlow) -> None:
    named = {name: f"{subject.kind}.{name}" for name in (subject.initial, subject.escalation)}
    if subject.rework:
        named[subject.rework] = f"{subject.kind}.rework"
    for rule in subject.always:
        named |= {name: f"{subject.kind}.always.{rule.id}" for name in (rule.to, *rule.excluded) if name}
    _require_stages(subject, named)
    for stage in subject.stages.values():
        where = f"{subject.kind}.{stage.name}"
        named = {rule.to: f"{where}.{rule.id}" for rule in stage.rules if rule.to}
        if stage.on_exhausted not in ("", ALERT):
            named[stage.on_exhausted] = f"{where}.on_exhausted"
        _require_stages(subject, named)
        if stage.members_at:
            _require_stages(flow.subjects["request"], {stage.members_at: f"{where}.members_at"})
        _check_limits(flow, stage, where)
        for rule in stage.rules:
            _refuse_if(bool(rule.after), where, f"{rule.id} acts at once; only a notice waits for `after`")
        for notice in stage.notices:
            _refuse_if(
                notice.do not in _NOTICE_KINDS or bool(notice.to), where, f"{notice.id} may only tell people"
            )


def _check_limits(flow: Flow, stage: Stage, where: str) -> None:
    _refuse_if(
        bool(stage.follows) and stage.follows not in flow.subjects, where, f"nothing called {stage.follows}"
    )
    _refuse_if(
        stage.ended and any(rule.to for rule in stage.rules), where, "an ended stage has no next stage"
    )
    closed = bool(stage.follows) or stage.ended
    _refuse_if(
        not closed and not (stage.deadline and stage.on_exhausted), where, "needs deadline and on_exhausted"
    )
    retried = any(rule.do in RETRIED for rule in stage.rules)
    _refuse_if(retried and not stage.attempts, where, "a job that may be tried again needs attempts")


def _require_stages(subject: SubjectFlow, named: Mapping[str, str]) -> None:
    for name, where in named.items():
        _refuse_if(name not in subject.stages, where, f"{name!r} is not a stage of {subject.kind}")


def _check_graph(flow: Flow, subject: SubjectFlow) -> None:
    starts = [subject.initial]
    if subject.kind == "request":
        starts += [stage.members_at for stage in flow.subjects["batch"].stages.values() if stage.members_at]
    lost, stuck = unreachable(subject, starts), endless(subject)
    _refuse_if(bool(lost), subject.kind, f"nothing leads to {', '.join(lost)}")
    _refuse_if(bool(stuck), subject.kind, f"no ended stage can be reached from {', '.join(stuck)}")
    for stage in subject.stages.values():
        for target, cause in targets(subject, stage):
            where = f"{subject.kind}.{stage.name} ({cause})"
            _refuse_if(target == stage.name, where, "it moves to itself")
            leads_back = stage.landed and not _is_final(subject.stages[target])
            _refuse_if(leads_back, where, "a landed stage may only lead to one that is landed or ended")


def _is_final(stage: Stage) -> bool:
    return stage.landed or stage.ended


def _check_escalation(flow: Flow, subject: SubjectFlow) -> None:
    """Only an answer leaves the stage where a person is asked, or the flow could go in circles for ever.

    Arriving there is what stops a circle, and leaving it starts the count of moves again.
    """
    stage = subject.stages[subject.escalation]
    restarts = (
        rule
        for rule in subject.always
        if stage.name not in rule.excluded and rule.to and not _is_final(subject.stages[rule.to])
    )
    for rule in (*stage.rules, *restarts):
        answered = any(
            flow.facts[condition.fact].collector == "answers" and condition.operator is not Operator.ABSENT
            for condition in rule.when
        )
        where = f"{subject.kind}.{stage.name}.{rule.id}"
        _refuse_if(bool(rule.to) and not answered, where, "only a person's answer may leave this stage")
    target = subject.stages.get(stage.on_exhausted)
    _refuse_if(
        target is not None and not target.ended,
        f"{subject.kind}.{stage.name}",
        "on_exhausted may only be alert or an ended stage, because nobody answered",
    )

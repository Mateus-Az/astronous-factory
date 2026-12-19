"""Where a subject may go in a flow, so that a flow with a dead end or an endless circle can be refused.

Answers questions about the stages; `flow_checks` decides what is a defect.
"""

from collections.abc import Iterable, Iterator

from astronous.engine.flow import ALERT, Stage, SubjectFlow


def targets(subject: SubjectFlow, stage: Stage) -> Iterator[tuple[str, str]]:
    """Return every stage the engine may order from this one, with the rule that does it."""
    if stage.ended:
        return
    for rule in (*subject.always, *stage.rules):
        if rule.to and stage.name not in rule.excluded:
            yield rule.to, rule.id
    if stage.follows:
        return
    if stage.on_exhausted not in ("", ALERT):
        yield stage.on_exhausted, "on_exhausted"
    if not stage.landed and stage.name not in (subject.rework, subject.escalation):
        yield subject.escalation, "moves_without_person"


def unreachable(subject: SubjectFlow, starts: Iterable[str]) -> list[str]:
    reached: set[str] = set()
    pending = list(starts)
    while pending:
        name = pending.pop()
        if name not in reached:
            reached.add(name)
            pending += [target for target, _ in targets(subject, subject.stages[name])]
    return sorted(set(subject.stages) - reached)


def endless(subject: SubjectFlow) -> list[str]:
    """Return the stages from which nothing leads to an ended one. A stage that follows a batch ends with it."""
    leading = {name for name, stage in subject.stages.items() if stage.ended or stage.follows}
    while True:
        found = {
            name
            for name, stage in subject.stages.items()
            if name not in leading and any(target in leading for target, _ in targets(subject, stage))
        }
        if not found:
            return sorted(set(subject.stages) - leading)
        leading |= found

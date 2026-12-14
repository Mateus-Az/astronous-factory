"""The factory's own answer to the approval of a batch, for a project whose owner allows it.

It approves only a batch whose tests and evidence passed on the commit shown, through the same record as a person's
answer. A failed, missing or older check leaves the question to a person. It never rejects and never retries work.
"""

from collections.abc import Mapping

from astronous.coordinator import people
from astronous.coordinator.errors import RefusalError
from astronous.coordinator.rows import select_facts, select_subjects
from astronous.coordinator.store import Change
from astronous.engine.actions import Action
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.flow import Flow

FACTORY = "factory"
"""Who answered, in the record, when nobody did."""
APPROVAL = "approval.answer"
CHECKS = ("tests.result", "evidence.result")
"""What must have passed on the commit of the batch."""
ASKED = "asked"


def failed_checks(facts: Mapping[str, Fact], commit: str) -> list[str]:
    """Return the checks that did not pass on this commit, as `name is value on basis`; empty when all passed."""
    failed = []
    for name in CHECKS:
        fact = facts.get(name)
        if fact is None or fact.status is not FactStatus.KNOWN:
            failed.append(f"{name} is missing")
        elif fact.value != "passed" or fact.basis != commit:
            failed.append(f"{name} is {fact.value} on {fact.basis[:12] or 'nothing'}")
    return failed


def approve_if_proven(change: Change, flow: Flow, action: Action) -> str:
    """Approve the asked batch as the factory when its checks passed; return the outcome of the question and why."""
    if action.facts[:1] != (f"{action.subject}/{APPROVAL}",):
        return ASKED
    row = select_subjects(change.connection, [action.subject]).get(action.subject)
    question = change.connection.execute("SELECT basis FROM questions WHERE id = ?", (action.key,)).fetchone()
    if row is None or question is None:
        return ASKED
    keys = [f"{row.id}/{name}" for name in CHECKS]
    found = select_facts(change.connection, keys)
    facts = {key.removeprefix(f"{row.id}/"): fact for key, fact in found.items()}
    if failed := failed_checks(facts, row.commit):
        return f"{ASKED}: {', '.join(failed)}"
    reason = f"{FACTORY} approved: {' and '.join(CHECKS)} passed on {row.commit[:12]}"
    given = people.Answer(action.key, "approve", FACTORY, question["basis"], note=reason)
    try:
        people.answer_as_factory(change, flow, given)
    except RefusalError as error:
        return f"{ASKED}: {error.message}"
    return reason

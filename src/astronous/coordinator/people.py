"""Questions to people and messages to running agents. An answer counts only for the commit that was shown."""

import json
from collections.abc import Mapping
from dataclasses import dataclass

from astronous.coordinator.errors import RefusalError, invalid, not_found
from astronous.coordinator.rows import SubjectRow, dump, select_subjects, store_fact
from astronous.coordinator.store import Change
from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import Binding, Fact
from astronous.engine.flow import Flow

ANSWERS = "answers"
"""Collector, in the flow, of the facts that come from a person."""
REJECTED = "approval.rejected"
_TEXTS = {
    "deliver_what_is_ready": "This work is taking long. Deliver what is ready now and list what remains.",
    "collision": "Another open request changes the same code in another direction. Keep your change small.",
}
OVERDUE_AFTER_S = 900.0


@dataclass(frozen=True)
class Answer:
    question: str
    answer: str
    by: str
    basis: str
    note: str = ""
    members: tuple[str, ...] = ()
    """For a rejected batch, the requests to send back; none means all of them."""


def ask(change: Change, flow: Flow, action: Action, row: SubjectRow | None) -> None:
    """Store a question, bound to the commit or the stay it is about."""
    arguments = action.arguments
    fact = action.facts[0] if action.facts else ""
    definition = flow.facts.get(fact.removeprefix(f"{action.subject}/"))
    has_answer_fact = definition is not None and definition.collector == ANSWERS
    # A question about a commit shows its evidence; one about a stay has to say how the batch came to be there.
    is_stuck = definition is not None and definition.bound is Binding.ENTRY and row and row.members
    why = f": {_last_move(change, action.subject)}" if is_stuck else ""
    change.connection.execute(
        "INSERT OR IGNORE INTO questions (id, purpose, subject, fact, entry, basis, text, options, evidence, asked_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            action.key,
            str(arguments.get("job", "")),
            action.subject,
            fact if has_answer_fact else "",
            action.entry,
            _basis(flow, fact.removeprefix(f"{action.subject}/"), row) if has_answer_fact else "",
            _describe(action, row) + why,
            dump(arguments.get("choices", []) if has_answer_fact else []),
            dump(_evidence(change, action.subject)),
            change.now,
        ),
    )


def answer(change: Change, flows: Mapping[str, Flow], given: Answer) -> None:
    """Record what a person decided.

    Raises:
        RefusalError: The question is closed, the person may not answer it, or what it was about changed.
    """
    question = change.connection.execute("SELECT * FROM questions WHERE id = ?", (given.question,)).fetchone()
    if not question:
        raise not_found(f"question {given.question}")
    if question["answer"] is not None:
        if (question["answer"], question["answered_by"]) == (given.answer, given.by):
            return
        raise RefusalError(
            409, "already_answered", f"{question['answered_by']} already answered {question['answer']}"
        )
    row = select_subjects(change.connection, [question["subject"]]).get(question["subject"])
    flow = flows[row.project] if row else next(iter(flows.values()))
    _require_allowed(flow, question["purpose"], given.by)
    options = json.loads(question["options"])
    if options and given.answer not in options:
        raise invalid(
            f"{given.answer!r} is not an answer to this question", f"Use one of {', '.join(options)}"
        )
    name = question["fact"].removeprefix(f"{question['subject']}/")
    is_current = not name or (row is not None and _basis(flow, name, row) == question["basis"] == given.basis)
    if not is_current or (row and row.entry != question["entry"]):
        raise RefusalError(
            409, "stale_question", "what this question is about has changed", "Read the questions again"
        )
    change.connection.execute(
        "UPDATE questions SET answer = ?, answered_by = ?, answered_at = ? WHERE id = ?",
        (given.answer, given.by, change.now, given.question),
    )
    if name and row:
        _store_answer(change, row, question["fact"], question["basis"], given)
    change.due.add(question["subject"])


def notify(change: Change, action: Action) -> int:
    """Leave a message for the agents that work on a subject, or on the requests a fact names."""
    topic = str(action.arguments.get("job", ""))
    found = action.arguments.get("facts")
    values = (
        [fact["value"] for fact in found.values() if isinstance(fact, Mapping)]
        if isinstance(found, Mapping)
        else []
    )
    named = [str(item) for value in values if isinstance(value, list) for item in value]
    subjects = [action.subject, *named]
    marks = ", ".join("?" * len(subjects))
    query = f"SELECT key FROM jobs WHERE status = 'leased' AND kind = 'start_agent' AND subject IN ({marks})"
    jobs = change.connection.execute(query, subjects).fetchall()
    text = _TEXTS.get(topic, f"{topic}: {action.reason}")
    change.connection.executemany(
        "INSERT INTO messages (job_key, text, priority, sent_at) VALUES (?, ?, 'normal', ?)",
        [(job["key"], text, change.now) for job in jobs],
    )
    return len(jobs)


def _store_answer(change: Change, row: SubjectRow, key: str, basis: str, given: Answer) -> None:
    reason = given.note or f"{given.by} answered {given.answer}"
    facts = {
        key: Fact(given.answer, observed_at=change.now, basis=basis, evidence=given.question, reason=reason)
    }
    if given.answer == "reject":
        rejected = [
            member["id"] for member in row.members if not given.members or member["id"] in given.members
        ]
        facts[f"{row.id}/{REJECTED}"] = Fact(rejected, observed_at=change.now, basis=basis, reason=reason)
    for name, fact in facts.items():
        store_fact(change.connection, name, fact)
        change.facts.add(name)
    # A person looked at it, so the count of moves without one starts again.
    change.connection.execute("UPDATE subjects SET moves = 0 WHERE id = ?", (row.id,))


def _require_allowed(flow: Flow, purpose: str, person: str) -> None:
    people = flow.people.get(purpose, ())
    if person not in people:
        raise RefusalError(
            403,
            "not_allowed",
            f"{person or 'nobody'} may not answer {purpose}",
            f"Ask one of {', '.join(people)}",
        )


def _basis(flow: Flow, name: str, row: SubjectRow | None) -> str:
    if row is None:
        return ""
    return row.commit if flow.facts[name].bound is Binding.COMMIT else f"e{row.entry}"


def _describe(action: Action, row: SubjectRow | None) -> str:
    """Say what a person has to know: why it stopped, or what the batch contains."""
    if row is None:
        return action.reason
    if row.members:
        return f"{row.id}: {len(row.members)} request(s): {', '.join(member['id'] for member in row.members)}"
    return f"{row.state.get('title') or row.id}: {row.state.get('reason') or action.reason}"


def _last_move(change: Change, subject: str) -> str:
    """Return why a subject is where it is. A request keeps this in its own record; a batch does not."""
    query = (
        "SELECT reason FROM decisions WHERE subject = ? AND outcome = 'done' AND action_key LIKE ? "
        "ORDER BY journal_id DESC LIMIT 1"
    )
    row = change.connection.execute(query, (subject, f"{subject}/{ActionKind.MOVE}:%")).fetchone()
    return str(row["reason"]) if row else ""


def _evidence(change: Change, subject: str) -> list[dict[str, object]]:
    rows = change.connection.execute(
        "SELECT evidence.name, variant, sha256, size, media_type FROM evidence JOIN jobs ON jobs.key = job_key "
        "WHERE jobs.subject = ? ORDER BY jobs.created_at DESC, evidence.name, variant LIMIT 100",
        (subject,),
    )
    return [dict(row) for row in rows]

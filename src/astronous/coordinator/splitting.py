"""Opens the slices of a plan that a person accepted, in the transaction that stores the answer.

The request itself becomes the last slice and waits for the others, so whoever depends on it still waits for the whole.
"""

import json
from collections.abc import Sequence
from dataclasses import replace

from astronous.coordinator.active import Active
from astronous.coordinator.errors import RefusalError
from astronous.coordinator.intake import NewRequest, create_request
from astronous.coordinator.moves import replace_request
from astronous.coordinator.rows import REQUEST, SubjectRow, select_subjects
from astronous.coordinator.slices import PLAN_ANSWER, PLANNER, SLICE_OF, Slice, read_slices
from astronous.coordinator.store import Change
from astronous.engine.state.model import from_record

_ACCEPT = "accept"


def open_accepted(change: Change, active: Active, question: str) -> None:
    """Create the slices of a plan when the answer of this question accepted one.

    Raises:
        RefusalError: The queue has no room, or the plan no longer passes the rules. The answer is not recorded then.
    """
    asked = change.connection.execute(
        "SELECT subject, answer FROM questions WHERE id = ? AND fact LIKE ?", (question, f"%/{PLAN_ANSWER}")
    ).fetchone()
    if not asked or asked["answer"] != _ACCEPT:
        return
    row = select_subjects(change.connection, [asked["subject"]])[asked["subject"]]
    rules = active.configuration.rules.get("decomposer")
    slices, errors = read_slices(str(row.state["title"]), _last_plan(change, row.id), rules)
    if errors:
        raise RefusalError(409, "stale_plan", "; ".join(errors), "Refuse it, or change rules.decomposer back")
    _open(change, active, row, slices)


def _open(change: Change, active: Active, row: SubjectRow, slices: Sequence[Slice]) -> None:
    configuration, flow = active.configuration, active.flows[row.project]
    names: dict[str, str] = {}
    for item in slices[:-1]:
        new = NewRequest(
            project=row.project,
            title=item.title,
            text=item.text,
            done_when=item.done_when,
            areas=item.areas,
            depends_on=tuple(names[key] for key in item.after),
            priority=row.priority,
            risk=_risk(item, row, active),
            attachments=tuple((file["name"], file["sha256"]) for file in row.plan.get("attachments", ())),
        )
        limit = configuration.factory.queued_requests
        names[item.key], _ = create_request(change, configuration.projects[row.project], flow, new, limit)
        child = select_subjects(change.connection, [f"{REQUEST}/{names[item.key]}"])[
            f"{REQUEST}/{names[item.key]}"
        ]
        replace_request(change, child, from_record(child.state), {SLICE_OF: row.id})
    last, done = slices[-1], ", ".join(names.values())
    request = replace(
        from_record(row.state),
        depends_on=tuple(f"{REQUEST}/{name}" for name in names.values()),
        areas=last.areas,
        risk=_risk(last, row, active),
    )
    plan = {
        "text": f"{last.title}\n{last.text}\n\nThe other parts of this request are on the base already: {done}.",
        "done_when": f"{last.done_when}\n{row.plan['done_when']}",
        "asked": row.plan["text"],
        **({"attachments": row.plan["attachments"]} if "attachments" in row.plan else {}),
    }
    replace_request(change, row, request, {"plan": plan, SLICE_OF: row.id})


def _risk(item: Slice, row: SubjectRow, active: Active) -> str:
    """Return the risk the planner gave, unless this factory does not know the word."""
    return item.risk if item.risk in active.policy.risk_levels else str(row.state.get("risk", ""))


def _last_plan(change: Change, subject: str) -> object:
    row = change.connection.execute(
        "SELECT result FROM jobs WHERE subject = ? AND slot = ? AND status = 'finished' ORDER BY rank DESC LIMIT 1",
        (subject, f"start_agent:{PLANNER}"),
    ).fetchone()
    return (json.loads(row["result"]).get("output") or {}).get("slices") if row else None

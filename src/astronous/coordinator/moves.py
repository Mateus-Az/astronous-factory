"""Moves a request or a batch to another stage, inside the transaction of a cycle.

`engine.state` keeps its own guard over requests: a move it refuses fails here and is never forced.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from astronous.common.errors import StateError
from astronous.coordinator.held_groups import hold_group
from astronous.coordinator.rows import BATCH, REQUEST, SubjectRow, dump, select_subjects
from astronous.coordinator.store import Change
from astronous.engine.actions import Action
from astronous.engine.flow import Flow
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.model import Facts, Request, from_record, to_record
from astronous.engine.state.settings import Settings
from astronous.engine.state.transitions import Order, follow_git, transition

_GOOD_NEWS = ("accept", "approve", "passed")
"""Answers that send no work back, so no builder has to read them."""


@dataclass(frozen=True)
class Mover:
    settings: Settings
    flow: Flow

    def move(self, change: Change, row: SubjectRow, action: Action) -> None:
        """Move a subject, and the members of a batch with it.

        Raises:
            StateError: The request may not make this move. Nothing is stored.
        """
        if row.kind == REQUEST:
            follows = self.flow.subjects[REQUEST].stages[action.to].follows
            self._move_request(change, replace(row, batch=row.batch if follows else ""), action.to, action)
            if row.batch:
                change.facts.add(f"{row.batch}/members.changed")
        else:
            self._move_batch(change, row, action)

    def _move_batch(self, change: Change, row: SubjectRow, action: Action) -> None:
        arguments = action.arguments
        ended = self.flow.subjects[BATCH].stages[action.to].ended
        returned = _names(arguments.get("returned"))
        if arguments.get("members_to"):
            members = select_subjects(change.connection, [member["id"] for member in row.members])
            for member in members.values():
                # A member that left moves by its own rules; the batch no longer speaks for it.
                if member.batch == row.id:
                    to = arguments["returned_to"] if member.id in returned else arguments["members_to"]
                    self._move_request(
                        change,
                        replace(member, batch="" if ended else row.id),
                        str(to),
                        action,
                        escalates=True,
                    )
            if ended and not returned:
                hold_group(change, row, action)
        _store(change, row, action.to, row.commit, row.record, ended)
        change.facts.add(f"repository/{row.project}/batch_plan.ready")

    def _move_request(
        self, change: Change, row: SubjectRow, to: str, action: Action, *, escalates: bool = False
    ) -> None:
        if to == row.stage:
            change.connection.execute("UPDATE subjects SET batch = ? WHERE id = ?", (row.batch, row.id))
            return
        request = self._apply(from_record(row.state), to, action, change.now)
        if escalates and request.stage == self.settings.roles.escalation:
            # Returned too often: a person decides about it. Its batch has to end, or it holds every other member.
            to = request.stage
        if request.stage != to:
            raise StateError(
                f"{row.id} stays in {request.stage}: {request.reason or 'its work is not finished'}"
            )
        record = {**row.record, "request": to_record(request)}
        feedback = _feedback(action)
        if feedback:
            record["feedback"] = feedback
        _store(change, row, to, row.commit, record, self.flow.subjects[REQUEST].stages[to].ended)
        if collecting_stage(self.flow) in (to, row.stage):
            change.facts.add(f"repository/{row.project}/batch_plan.ready")

    def _apply(self, request: Request, to: str, action: Action, now: float) -> Request:
        roles = self.settings.roles
        if to == roles.done:
            branch = replace(request.branch, merged=True, merge_reason=action.reason)
            return follow_git(self.settings, replace(request, branch=branch), Facts(now))
        stage = self.settings.stages[request.stage]
        if to == roles.verification and stage.bound_to_commit:
            return follow_git(self.settings, request, Facts(now, commit_changed=True))
        evidence = _evidence(request, action, now) if to in stage.verdict_for else ()
        return transition(self.settings, request, Order(to, action.reason, evidence), Facts(now))


def collecting_stage(flow: Flow) -> str:
    """Return the stage where requests wait to enter a batch."""
    batch = flow.subjects[BATCH]
    return batch.stages[batch.initial].members_at


def set_commit(change: Change, row: SubjectRow, commit: str, extra: Mapping[str, Any] | None = None) -> None:
    """Record the new head of a request or a batch; everything known about the old one stops counting."""
    record = {**row.record, **(extra or {})}
    if row.kind == REQUEST:
        request = from_record(row.state)
        branch = replace(request.branch, commit=commit, work_commit=commit, ahead=1, missing=1, merged=False)
        record["request"] = to_record(replace(request, branch=branch))
    _store_record(change, row, commit, record)
    if row.batch:
        change.facts.add(f"{row.batch}/members.changed")


def replace_request(change: Change, row: SubjectRow, request: Request, extra: Mapping[str, Any]) -> None:
    """Store other content of a request that stays where it is."""
    _store_record(change, row, row.commit, {**row.record, **extra, "request": to_record(request)})


def _store(
    change: Change, row: SubjectRow, stage: str, commit: str, record: Mapping[str, Any], ended: bool
) -> None:
    change.connection.execute(
        "UPDATE subjects SET stage = ?, entry = entry + 1, version = version + 1, moves = moves + 1, since = ?, "
        "ended = ?, returned = ?, commit_id = ?, batch = ?, record = ? WHERE id = ?",
        (
            stage,
            change.now,
            ended,
            int(record.get("request", {}).get("round", 1)) > 1,
            commit,
            row.batch,
            dump(record),
            row.id,
        ),
    )
    change.due.add(row.id)
    if ended:
        change.facts.add(f"{row.id}/ended")
        change.released.append(row.id)


def _store_record(change: Change, row: SubjectRow, commit: str, record: Mapping[str, Any]) -> None:
    change.connection.execute(
        "UPDATE subjects SET version = version + 1, commit_id = ?, record = ? WHERE id = ?",
        (commit, dump(record), row.id),
    )
    change.due.add(row.id)


def _names(value: object) -> frozenset[str]:
    return frozenset(str(item) for item in value) if isinstance(value, list | tuple) else frozenset()


def _feedback(action: Action) -> list[dict[str, Any]]:
    """Keep what the next builder must read: the reasons of the facts behind a move."""
    found = action.arguments.get("facts")
    facts = found if isinstance(found, Mapping) else {}
    return [
        {"fact": name, "value": fact["value"], "reason": fact["reason"]}
        for name, fact in sorted(facts.items())
        if isinstance(fact, Mapping) and fact.get("reason") and fact["value"] not in _GOOD_NEWS
    ]


def _evidence(request: Request, action: Action, now: float) -> tuple[Evidence, ...]:
    """Put the facts that allowed a move in the form the guard of `engine.state` checks."""
    found = action.arguments.get("facts")
    facts = found if isinstance(found, Mapping) else {}
    verdicts = [
        fact for fact in facts.values() if isinstance(fact, Mapping) and isinstance(fact["value"], str)
    ]
    passed = bool(verdicts) and all(fact["value"] in ("passed", "approve", "accept") for fact in verdicts)
    text = json.dumps({"commit": request.branch.commit, "round": request.round, "passed": passed})
    return (Evidence(f"decision {action.key}", now, text),)

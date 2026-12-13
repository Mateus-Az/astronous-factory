"""Joins the engine with the request state: reads a request as a subject, and moves it through the tracker.

`state` keeps its own guard: a move it refuses fails here and is never forced.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from astronous.common.clock import Clock
from astronous.common.errors import StateError
from astronous.engine.actions import Action, Outcome, OutcomeStatus
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.model import Request
from astronous.engine.state.settings import Settings
from astronous.engine.state.transitions import Order, StaleOrderError
from astronous.engine.subjects import Subject

KIND = "request"


@dataclass(frozen=True)
class Plan:
    """What planning says about a request, beyond its state."""

    priority: int = 0
    profile: str = "default"
    areas: tuple[str, ...] = ()


def to_subject(request: Request, plan: Plan, settings: Settings) -> Subject:
    """Describe a request to the engine; its work is added later, by the journal."""
    return Subject(
        kind=KIND,
        id=request.id,
        stage=request.stage,
        entry=len(request.history) + 1,
        version=len(request.history) + 1,
        since=request.since,
        round=request.round,
        reworks=request.reworks,
        moves=_moves_without_person(request, settings),
        commit=request.branch.commit,
        priority=plan.priority,
        profile=plan.profile,
        repository=request.repository or settings.repository,
        areas=plan.areas,
    )


class RequestTracker(Protocol):
    """The part of `state.tracker.Tracker` that moves requests."""

    def move(self, request_id: str, order: Order) -> Request: ...

    def reconcile(self) -> object: ...


@dataclass(frozen=True)
class RequestMover:
    """Performs the moves of requests."""

    settings: Settings
    tracker: RequestTracker
    load: Callable[[str], Request]
    read_evidence: Callable[[str], Evidence]
    """Reads the verdict a fact names in `evidence`."""
    clock: Clock

    def find(self, action: Action) -> Outcome | None:
        request = self.load(_request_id(action))
        entry = len(request.history) + 1
        if entry == action.entry:
            return None
        arrived = entry == action.entry + 1 and request.stage == action.to
        return self._outcome(action, request, OutcomeStatus.DONE if arrived else OutcomeStatus.STALE)

    def perform(self, action: Action) -> Outcome:
        """Move a request; `failed` when the state refuses, `stale` when the request is no longer the one decided."""
        found = self.find(action)
        if found:
            return found
        request = self.load(_request_id(action))
        if request.branch.commit != action.arguments.get("commit"):
            return self._outcome(action, request, OutcomeStatus.STALE)
        try:
            self._move(action, request)
        except StaleOrderError as error:
            return Outcome(action.key, OutcomeStatus.STALE, self.clock(), str(error))
        except StateError as error:
            return Outcome(action.key, OutcomeStatus.FAILED, self.clock(), str(error))
        return self.find(action) or Outcome(
            action.key, OutcomeStatus.FAILED, self.clock(), "Git does not confirm this move yet"
        )

    def _move(self, action: Action, request: Request) -> None:
        stage = self.settings.stages[request.stage]
        if action.to == self.settings.roles.verification and action.to not in stage.next:
            # Only Git may send a checked request back, so the tracker has to see the new commit itself.
            # LIMIT: this looks at every open request; change it when the tracker can follow a single one.
            self.tracker.reconcile()
            return
        names = _evidence_names(action) if action.to in stage.verdict_for else []
        evidence = tuple(self.read_evidence(name) for name in names)
        order = Order(action.to, action.reason, evidence, action.entry, request.branch.commit)
        self.tracker.move(request.id, order)

    def _outcome(self, action: Action, request: Request, status: OutcomeStatus) -> Outcome:
        reason = f"{request.id} is in {request.stage} at commit {request.branch.commit or 'none'}"
        return Outcome(action.key, status, self.clock(), reason)


def _request_id(action: Action) -> str:
    return action.subject.removeprefix(f"{KIND}/")


def _evidence_names(action: Action) -> list[str]:
    facts = action.arguments.get("facts")
    found = facts.values() if isinstance(facts, Mapping) else ()
    return [str(fact["evidence"]) for fact in found if isinstance(fact, Mapping) and fact["evidence"]]


def _moves_without_person(request: Request, settings: Settings) -> int:
    count = 0
    for move in reversed(request.history):
        if settings.stages[move.source].waits_for_person:
            break
        count += 1
    return count

"""A pretend world: it does what the engine orders and answers with invented facts. It starts nothing.

Agents always deliver, checks pass and people approve, except for the one job asked to fail the first time.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from astronous.cli.simulation.places import Places
from astronous.cli.simulation.population import Population
from astronous.config.model import Configuration, Project
from astronous.coordinator.capacity import Pools
from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import LIMIT, Fact, FactStatus, JsonValue, declared_job, shared_key
from astronous.engine.subjects import State, Subject

MINUTES: Mapping[str, float] = {"builder": 40, "reviewer": 10, "assemble": 2, "isolate": 15, "person": 20}
"""Assumed lengths, only to put the decisions in an order; nothing here was measured."""
OTHER_MINUTES = 1.0
GATE_SHARE = 0.25
"""A gate is assumed to take this part of its timeout."""

_QUIET: Mapping[str, JsonValue] = {
    "cancel.requested": False,
    "hold.requested": False,
    "dependencies.open": [],
    "dependencies.cancelled": [],
    "message.overdue": False,
    "members.changed": False,
    "base.current": True,
    "git.merged": False,
    "collision.open": [],
}
"""Facts of a day on which nothing goes wrong."""
_WORK = (ActionKind.START_AGENT, ActionKind.RUN, ActionKind.MERGE, ActionKind.CLEAN_UP)


@dataclass(frozen=True)
class Pending:
    """Something that ends later: a job, or the answer of a person."""

    ends_at: float
    action: Action


class World:
    def __init__(
        self, configuration: Configuration, project: Project, population: Population, failing: str
    ) -> None:
        self._gates = {job: configuration.gates[name] for job, name in project.gates.items()}
        self._reviewers = frozenset(project.reviewers)
        self._places = Places(configuration, project)
        self._pools = Pools()
        self._population = population
        self._failing = failing
        self._facts: dict[str, Fact] = {}
        self._verdicts: dict[str, set[str]] = {}
        self._pending: dict[str, Pending] = {}

    def state(self) -> State:
        return State(self._population.open(), self._pools.used())

    def next_end(self) -> float | None:
        return min((item.ends_at for item in self._pending.values()), default=None)

    def facts(self, keys: Iterable[str], now: float) -> dict[str, Fact]:
        return {key: replace(self._fact(key), observed_at=now) for key in keys}

    def limits(self, now: float) -> dict[str, Fact]:
        return {
            shared_key(LIMIT, name): Fact(count, observed_at=now)
            for name, count in self._places.limits.items()
        }

    def offer(self, now: float, subject_key: str, job: str, used: Mapping[str, int]) -> Fact:
        profile = self._population[subject_key].profile.partition("/")[2]
        return replace(self._places.offers(job, profile, used), observed_at=now)

    def finish(self, now: float) -> None:
        """End what is due and leave its result as facts."""
        for key in sorted(key for key, item in self._pending.items() if item.ends_at <= now):
            action = self._end(key, now)
            self._leave_result(self._population[action.subject], action)

    def perform(self, action: Action, now: float) -> None:
        subject = self._population[action.subject]
        self._population.change(subject.key, issued=subject.issued | {action.key})
        if action.to:
            self._population.move(action, now)
            self._release_ended(subject.key)
        if action.kind is ActionKind.CREATE_BATCH:
            self._population.create_batch(now)
        elif action.kind is ActionKind.STOP_WORK:
            self._end(str(action.arguments["work"]), now)
        elif action.kind is ActionKind.ASK_PERSON:
            self._pending[action.key] = Pending(now + MINUTES["person"] * 60, action)
        elif action.kind in _WORK:
            self._begin(action, now)

    def _begin(self, action: Action, now: float) -> None:
        self._population.open_work(action)
        uses = action.arguments.get("uses")
        amounts = uses.items() if isinstance(uses, Mapping) else ()
        self._pools.take(action.key, {name: count for name, count in amounts if isinstance(count, int)})
        holds = action.arguments.get("holds")
        if isinstance(holds, Mapping):
            self._pools.take(action.subject, holds)  # type: ignore[arg-type]
        self._pending[action.key] = Pending(now + self._minutes(_job(action)) * 60, action)

    def _release_ended(self, subject: str) -> None:
        """Give back the place of a request that ended, alone or with its batch."""
        open_subjects = {item.key for item in self._population.open()}
        for key in {subject, *self._population.members(subject)} - open_subjects:
            self._pools.release(key)

    def _end(self, key: str, now: float) -> Action:
        action = self._pending.pop(key).action
        self._pools.release(key)
        self._population.close_work(action.subject, key, now)
        return action

    def _minutes(self, job: str) -> float:
        if job in self._gates:
            return self._gates[job].timeout * GATE_SHARE / 60
        return MINUTES.get(job, OTHER_MINUTES)

    def _fact(self, key: str) -> Fact:
        if key in self._facts:
            return self._facts[key]
        subject_key, _, name = key.rpartition("/")
        return self._assume(self._population[subject_key], name)

    def _assume(self, subject: Subject, name: str) -> Fact:
        if name == "plan.status":
            return Fact("accepted", basis=f"r{subject.round}")
        if name == "review.missing":
            missing = self._reviewers - self._verdicts.get(subject.commit, set())
            return Fact(sorted(missing), basis=subject.commit)
        if name == "batch_plan.ready":
            ready = self._population.ready_for_batch()
            # By commit: the same request with new work is another batch, and the engine orders one per basis.
            basis = "+".join(self._population[f"request/{name}"].commit for name in ready)
            return Fact(list(ready), basis=basis)
        if job := declared_job(name):
            return Fact(job in self._gates)
        if name in _QUIET:
            return Fact(_QUIET[name], basis=subject.commit)
        return Fact(status=FactStatus.ABSENT)

    def _leave_result(self, subject: Subject, action: Action) -> None:
        job = _job(action)
        if action.kind is ActionKind.ASK_PERSON:
            self._leave_answer(subject, job)
        elif action.kind is ActionKind.MERGE:
            for item in (subject, *map(self._population.__getitem__, self._population.members(subject.key))):
                self._set(item, "git.merged", True, item.commit)
        elif action.kind is ActionKind.START_AGENT and action.arguments.get("item"):
            self._leave_verdict(subject, job, str(action.arguments["item"]))
        elif action.kind is ActionKind.START_AGENT:
            self._population.change(subject.key, commit=f"{subject.id}.{subject.round}")
            self._set(subject, "delivery.status", "delivered", f"r{subject.round}")
        elif action.kind is ActionKind.RUN:
            self._leave_job_result(subject, job)

    def _leave_answer(self, subject: Subject, purpose: str) -> None:
        if purpose == "approve_batch":
            self._set(subject, "approval.answer", "approve", subject.commit)
        else:
            self._set(subject, "answer.choice", "retry", f"e{subject.entry}")
        self._population.change(subject.key, moves=0)

    def _leave_verdict(self, subject: Subject, job: str, reviewer: str) -> None:
        verdicts = self._verdicts.setdefault(subject.commit, set())
        verdicts.add(reviewer)
        if verdicts >= self._reviewers:
            result = "changes" if self._fails(job) else "approve"
            self._set(subject, "review.result", result, subject.commit)

    def _leave_job_result(self, subject: Subject, job: str) -> None:
        stay = f"e{subject.entry}"
        if job == "isolate":
            culprit = self._population.members(subject.key)[0].partition("/")[2]
            self._set(subject, "isolation.culprits", [culprit], stay)
            self._set(subject, "isolation.result", "found", stay)
            return
        result = "failed" if self._fails(job) else "passed"
        if job == "assemble":
            self._population.change(subject.key, commit=f"{subject.id}.{subject.entry}")
            self._set(subject, "assembly.result", result, stay)
        else:
            self._set(subject, f"{job}.result", result, subject.commit)

    def _fails(self, job: str) -> bool:
        if job != self._failing:
            return False
        self._failing = ""
        return True

    def _set(self, subject: Subject, name: str, value: JsonValue, basis: str) -> None:
        self._facts[f"{subject.key}/{name}"] = Fact(value, basis=basis)


def _job(action: Action) -> str:
    return str(action.arguments.get("job", ""))

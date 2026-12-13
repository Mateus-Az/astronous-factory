"""A small pretend factory for the engine tests: real request rules, invented Git, machines, agents and people."""

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from astronous.common.files import read_yaml
from astronous.engine.actions import Action, ActionKind, Outcome, OutcomeStatus
from astronous.engine.facts import Binding, Fact, FactStatus
from astronous.engine.flow import DEFAULT_FLOW, WATCHING
from astronous.engine.flow_checks import load_flow
from astronous.engine.journal import SqliteJournal
from astronous.engine.requests import Plan, RequestMover, to_subject
from astronous.engine.runner import Ports, Runner
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.model import Branch, Facts, Request
from astronous.engine.state.settings import DEFAULTS, Settings, parse_settings
from astronous.engine.state.transitions import Order, follow_git, transition
from astronous.engine.subjects import Subject

FLOW = load_flow(DEFAULT_FLOW)
NOW = 1_800_000_000.0
EVERYTHING = frozenset(ActionKind) - {ActionKind.WAIT}


def complete_settings() -> Settings:
    """The packaged request state plus the moves the packaged flow needs, whether or not it has them already."""
    stages = read_yaml(DEFAULTS)["stages"]
    missing = {name: ["cancelled"] for name in ("build", "gate", "review", "tests", "evidence", "rework")}
    missing |= {"queue": ["escalated"], "batch": ["cancelled", "escalated"]}
    for name, targets in missing.items():
        stages[name]["next"] += [target for target in targets if target not in stages[name]["next"]]
    return parse_settings({"stages": stages})


SETTINGS = complete_settings()


def offer(machine: str, account: str = "account-a") -> dict[str, Any]:
    uses = {f"machine:{machine}": 1, f"account:{account}": 1}
    return {"id": f"{machine}/{account}", "machine": machine, "account": account, "uses": uses}


@dataclass
class Batch:
    id: str
    members: tuple[str, ...]
    stage: str = "batch"
    entry: int = 1
    since: float = NOW
    commit: str = ""


class World:
    """Git, machines and people as plain attributes. Every engine port reads or changes only these."""

    def __init__(self, connection: sqlite3.Connection | None = None) -> None:
        self.now = NOW
        self.connection = connection or sqlite3.connect(":memory:")
        self.requests: dict[str, Request] = {}
        self.plans: dict[str, Plan] = {}
        self.batches: dict[str, Batch] = {}
        self.watched: list[str] = ["repository/web-shop"]
        self.facts: dict[str, Fact] = {}
        self.performed: list[Action] = []
        self.launched: set[str] = set()
        self.failures: list[Exception] = []
        self.loads: list[int] = []
        self.offer_places("builder", "reviewer", "gate", "assemble", "tests", "evidence", "isolate")

    def offer_places(self, *jobs: str, limit: int = 9, machines: Sequence[str] = ("machine-a",)) -> None:
        for job in jobs:
            self.know(f"offers/{job}/default", [offer(machine) for machine in machines])
        for name in (*(f"machine:{machine}" for machine in machines), "account:account-a"):
            self.know(f"limit/{name}", limit)

    def add_request(self, name: str, plan: Plan | None = None) -> None:
        branch = Branch(f"work/{name}", "", "base", merge_reason="not merged")
        self.requests[name] = Request(name, "queue", branch, since=self.now, repository="web-shop")
        self.plans[name] = plan or Plan(areas=(f"src/{name}",))
        self.know(f"request/{name}/plan.status", "accepted", "r1")
        self.know(f"request/{name}/dependencies.open", [])

    def know(self, key: str, value: Any, basis: str = "", evidence: str = "") -> None:
        # Facts about capacity do not age here: the world is asked again in every cycle.
        self.facts[key] = Fact(value, FactStatus.KNOWN, self.now, basis, evidence)

    def commit_on(self, name: str, commit: str) -> None:
        branch = self.requests[name].branch
        self.requests[name] = replace(
            self.requests[name], branch=replace(branch, commit=commit, work_commit=commit, ahead=1, missing=1)
        )

    def runner(self, active: frozenset[ActionKind] = EVERYTHING) -> Runner:
        movers = {"request": self.request_mover(), "batch": BatchMover(self)}
        executors = dict.fromkeys(active, Recorder(self)) if active else {}
        collectors = dict.fromkeys({fact.collector for fact in FLOW.facts.values()}, self)
        ports = Ports(self, collectors, executors, movers, mask=lambda text: text.replace("hunter2", "***"))
        return Runner(FLOW, SqliteJournal(self.connection, active), ports, lambda: self.now)

    def request_mover(self) -> RequestMover:
        return RequestMover(SETTINGS, self, self.requests.__getitem__, self.read_evidence, lambda: self.now)

    def open_keys(self) -> Iterable[str]:
        requests = [f"request/{name}" for name in self.requests]
        return [*requests, *(f"batch/{name}" for name in self.batches), *self.watched]

    def load(self, keys: Sequence[str]) -> Sequence[Subject]:
        self.loads.append(len(keys))
        return [self.subject(key) for key in keys]

    def subject(self, key: str) -> Subject:
        kind, _, name = key.partition("/")
        if kind == "request":
            return to_subject(self.requests[name], self.plans[name], SETTINGS)
        if kind == "batch":
            batch = self.batches[name]
            return Subject(kind, name, batch.stage, batch.entry, since=batch.since, commit=batch.commit)
        return Subject(kind, name, WATCHING)

    def collect(self, keys: Sequence[str], now: float) -> Mapping[str, Fact]:
        absent = Fact(status=FactStatus.ABSENT, observed_at=now)
        return {
            key: replace(self.facts[key], observed_at=now) if key in self.facts else absent for key in keys
        }

    def move(self, request_id: str, order: Order) -> Request:
        moved = transition(SETTINGS, self.requests[request_id], order, Facts(self.now))
        self.requests[request_id] = moved
        return moved

    def reconcile(self) -> None:
        for name, request in self.requests.items():
            self.requests[name] = follow_git(SETTINGS, request, Facts(self.now, commit_changed=True))

    def read_evidence(self, name: str) -> Evidence:
        kind, _, identity = name.partition(":")
        verdict: dict[str, Any] = {"verdict": SETTINGS.accepted_verdicts[0]}
        if kind == "batch":
            members = self.batches[identity].members
            verdict["commits"] = {member: self.requests[member].branch.commit for member in members}
        else:
            request = self.requests[identity]
            verdict |= {"commit": request.branch.commit, "round": request.round}
        return Evidence(name, self.now, json.dumps(verdict))

    def merge(self, batch: str) -> None:
        """What Git shows after the batch reached the base."""
        for name in self.batches[batch].members:
            branch = self.requests[name].branch
            merged = replace(branch, ahead=0, missing=0, merged=True, merge_reason="in the base")
            self.requests[name] = replace(self.requests[name], branch=merged)
            self.know(f"request/{name}/git.merged", True, branch.commit)
        self.know(f"batch/{batch}/git.merged", True, self.batches[batch].commit)

    def rules(self) -> list[str]:
        return [action.rule for action in self.performed]

    def starts(self, job: str) -> list[Action]:
        kinds = (ActionKind.START_AGENT, ActionKind.RUN)
        return [
            action for action in self.performed if action.kind in kinds and action.arguments["job"] == job
        ]


@dataclass
class Recorder:
    """Performs every kind of action except moves, by writing down that it was asked."""

    world: World
    lease: float = 600.0
    asked: Counter[str] = field(default_factory=Counter)

    def find(self, action: Action) -> Outcome | None:
        if action.key not in self.world.launched:
            return None
        return self._outcome(action)

    def perform(self, action: Action) -> Outcome:
        if self.world.failures:
            raise self.world.failures.pop(0)
        self.world.performed.append(action)
        self.world.launched.add(action.key)
        if action.kind is ActionKind.CREATE_BATCH:
            members = action.arguments["facts"]["batch_plan.ready"]["value"]
            self.world.batches["b-1"] = Batch("b-1", tuple(members), since=self.world.now)
            return replace(self._outcome(action), touched=("batch/b-1",))
        return self._outcome(action)

    def _outcome(self, action: Action) -> Outcome:
        starts = action.kind in (ActionKind.START_AGENT, ActionKind.RUN, ActionKind.MERGE)
        status = OutcomeStatus.STARTED if starts else OutcomeStatus.DONE
        lease = self.world.now + self.lease if starts else 0.0
        return Outcome(action.key, status, self.world.now, lease_until=lease, session="session-a")


@dataclass
class BatchMover:
    """Moves a batch together with its members, each through the real request rules."""

    world: World

    def find(self, action: Action) -> Outcome | None:
        batch = self.world.batches[action.subject.partition("/")[2]]
        if batch.entry == action.entry:
            return None
        status = OutcomeStatus.DONE if batch.stage == action.to else OutcomeStatus.STALE
        return Outcome(action.key, status, self.world.now)

    def perform(self, action: Action) -> Outcome:
        batch = self.world.batches[action.subject.partition("/")[2]]
        self.world.performed.append(action)
        evidence = (self.world.read_evidence(f"batch:{batch.id}"),)
        for member in batch.members if "members_to" in action.arguments else ():
            is_returned = member in action.arguments["returned"]
            target = action.arguments["returned_to" if is_returned else "members_to"]
            if self.world.requests[member].stage != target:
                self.world.move(member, Order(target, action.reason, evidence))
        batch.stage, batch.entry, batch.since = action.to, batch.entry + 1, self.world.now
        touched = tuple(f"request/{member}" for member in batch.members)
        return Outcome(action.key, OutcomeStatus.DONE, self.world.now, touched=touched)


def bound_to(subject: Subject, fact: str) -> str:
    """Return the basis that makes a fact about the subject current."""
    bases = {
        Binding.COMMIT: subject.commit,
        Binding.ROUND: f"r{subject.round}",
        Binding.ENTRY: f"e{subject.entry}",
    }
    bound = FLOW.facts[fact].bound
    return bases.get(bound, "episode-a") if bound else ""

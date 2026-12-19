"""Plans the missing runs of two configurations and runs them within a cost limit.

It can stop anywhere: the next call starts from the results on disk.
"""

import math
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from astronous.common.errors import AdapterError
from astronous.quality.evaluation.agents import Agent
from astronous.quality.evaluation.model import AgentAnswer, Case, Ending, RunResult, Task
from astronous.quality.evaluation.store import ID_LENGTH, Ledger, Store
from astronous.quality.evaluation.trees import digest
from astronous.quality.evaluation.trial import Bench, run_trial

Progress = Callable[[str], None]


class End(StrEnum):
    COMPLETE = "complete"
    COST_LIMIT = "cost_limit"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Configuration:
    """One side of the comparison. `fingerprint` covers everything that can change its behavior."""

    name: str
    agent: Agent
    fingerprint: str
    description: dict[str, Any]


@dataclass(frozen=True)
class Campaign:
    name: str
    baseline: Configuration
    candidate: Configuration
    cases: tuple[Case, ...]
    repetitions: int
    cost_limit: float
    parallel: int
    max_unavailable: int


@dataclass(frozen=True)
class Planned:
    configuration: Configuration
    case: Case
    repetition: int
    run_id: str


_WAIT_TURN_S = 0.2


@dataclass(frozen=True)
class Outcome:
    end: End
    new_runs: int
    missing_runs: int
    spent: float


def plan(campaign: Campaign, judge_identity: str = "") -> Iterator[Planned]:
    """List every run in a fixed order, the two sides next to each other and taking turns to go first.

    Both sides then meet the same hour and the same load, and a stop at any point leaves complete pairs.
    """
    for repetition in range(1, campaign.repetitions + 1):
        for index, case in enumerate(campaign.cases):
            sides = (campaign.baseline, campaign.candidate)
            for side in sides if (repetition + index) % 2 else reversed(sides):
                yield Planned(side, case, repetition, run_id(side, case, repetition, judge_identity))


def run_id(configuration: Configuration, case: Case, repetition: int, judge_identity: str = "") -> str:
    key = digest(case.fingerprint, judge_identity) if case.needs_judge else case.fingerprint
    return f"{configuration.fingerprint[:ID_LENGTH]}/{case.name}-{key[:ID_LENGTH]}/{repetition:04d}"


def run_campaign(campaign: Campaign, store: Store, bench: Bench, report: Progress) -> Outcome:
    """Run what is missing. The caller holds `store.writing()`.

    Raises:
        AstronousError: A command or a case is broken; finished runs are kept.
    """
    identity = bench.judge.identity if bench.judge else ""
    for side in (campaign.baseline, campaign.candidate):
        store.describe(side.fingerprint, side.description)
    missing = [planned for planned in plan(campaign, identity) if store.load(planned.run_id) is None]
    return _Runner(campaign, store, bench, report).run(missing)


@dataclass(frozen=True)
class _Metered:
    """Reserves the cost of a run on disk just before its agent starts, so a crash cannot hide it."""

    agent: Agent
    ledger: Ledger
    token: str
    reserved: float

    def run(self, task: Task, stop: threading.Event) -> AgentAnswer:
        self.ledger.start(self.token, self.reserved)
        try:
            return self.agent.run(task, stop)
        except AdapterError:
            self.ledger.end(self.token, 0.0)  # It never started.
            raise


class _Runner:
    """The loop around the threads. Only this loop keeps results and counts."""

    def __init__(self, campaign: Campaign, store: Store, bench: Bench, report: Progress) -> None:
        self._campaign, self._store, self._bench, self._report = campaign, store, bench, report
        self._ledger: Ledger = store.ledger(campaign.name)
        self._spent = self._ledger.spent()
        self._running: dict[Future[RunResult], tuple[Planned, str]] = {}
        self._finished = 0
        self._unavailable = 0

    def run(self, missing: list[Planned]) -> Outcome:
        waiting = iter(missing)
        end = End.COMPLETE
        with ThreadPoolExecutor(self._campaign.parallel) as pool:
            try:
                following = next(waiting, None)
                while following or self._running:
                    end = self._obstacle() if following and end == End.COMPLETE else end
                    if following and end == End.COMPLETE and len(self._running) < self._campaign.parallel:
                        self._start(pool, following)
                        following = next(waiting, None)
                    elif self._running:
                        self._collect()
                    else:
                        break
            except BaseException:
                self._bench.stop.set()
                raise
        left = len(missing) - self._finished
        if left and end == End.COMPLETE:
            end = End.UNAVAILABLE
        return Outcome(end, self._finished, left, self._spent)

    def _obstacle(self) -> End:
        if self._unavailable >= self._campaign.max_unavailable:
            return End.UNAVAILABLE
        reserved = self._bench.run_cost_limit * (len(self._running) + 1)
        over = self._spent + reserved > self._campaign.cost_limit and not math.isclose(
            self._spent + reserved, self._campaign.cost_limit
        )
        if not over:
            return End.COMPLETE
        # A run in progress usually costs less than its reservation, so wait for it before giving up.
        if self._running:
            self._collect()
            return self._obstacle()
        return End.COST_LIMIT

    def _start(self, pool: ThreadPoolExecutor, planned: Planned) -> None:
        token = uuid.uuid4().hex
        agent = _Metered(planned.configuration.agent, self._ledger, token, self._bench.run_cost_limit)
        future = pool.submit(run_trial, self._bench, agent, planned.case, planned.repetition, planned.run_id)
        self._running[future] = planned, token

    def _collect(self) -> None:
        done: set[Future[RunResult]] = set()
        while not done:  # In turns, because Windows handles no signal during a wait.
            done, _ = wait(self._running, timeout=_WAIT_TURN_S, return_when=FIRST_COMPLETED)
        for future in sorted(done, key=lambda item: self._running[item][0].run_id):
            planned, token = self._running.pop(future)
            self._keep(planned, token, future.result())

    def _keep(self, planned: Planned, token: str, result: RunResult) -> None:
        label = f"{planned.configuration.name} {planned.case.name} {planned.repetition}"
        if result.ending == Ending.UNAVAILABLE:
            self._unavailable += 1
            self._report(f"{label}: agent unavailable, not counted")
        else:
            self._unavailable = 0
            self._finished += 1
            self._store.save(result)
            self._report(f"{label}: {'passed' if result.passed(count_judge=False) else 'failed'}")
        self._ledger.end(token, result.cost)
        self._spent += result.cost

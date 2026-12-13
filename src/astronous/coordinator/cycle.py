"""One cycle: take who is due, collect facts, let the engine decide, store the result. It holds no rule.

The cost follows the subjects that are due. When nothing changed, nothing is read and nothing is written.
"""

import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence

from astronous.config.model import Project
from astronous.coordinator.active import Active
from astronous.coordinator.capacity import all_limits
from astronous.coordinator.errors import StorageError
from astronous.coordinator.facts import FactReader
from astronous.coordinator.fairness import Candidate, Share
from astronous.coordinator.ledger import Cycle
from astronous.coordinator.memory import Memory
from astronous.coordinator.orders import release_held
from astronous.coordinator.placement import Offers, Task
from astronous.coordinator.planning import Decision, Due, decide_in_order, in_turn, is_news
from astronous.coordinator.rows import SubjectRow, select_facts, select_jobs, select_subjects, watched_subject
from astronous.coordinator.snapshot import describe_task, read_fleet, read_recent
from astronous.coordinator.store import Change, Store
from astronous.coordinator.waiting import Waiter
from astronous.engine.actions import ActionKind
from astronous.engine.facts import LIMIT, Fact
from astronous.engine.flow import Flow
from astronous.engine.records import encode
from astronous.engine.situation import required_facts

_log = logging.getLogger(__name__)
CANDIDATES = 50
"""Most subjects that free places wake in one cycle."""
PARKED_S = 60.0


class Cycles:
    """Used by one thread. `active` is asked at each cycle, so a reload takes effect at the next one."""

    def __init__(self, store: Store, memory: Memory, active: Callable[[], Active]) -> None:
        self._store = store
        self._memory = memory
        self._active = active

    def run(self) -> int:
        """Decide about everything due; return how many subjects were looked at."""
        active, now = self._active(), self._store.clock()
        limit = next(iter(active.flows.values())).limits.subjects_per_cycle if active.flows else 0
        # Before the tables are read: what is announced here is committed, so the reading below has it.
        due = self._memory.take_due(now, limit)
        with self._store.database.read() as connection:
            prepared = _Preparation(connection, active, self._memory, now)
            due += self._memory.waiting.take(CANDIDATES, prepared.shares(), prepared.can_place)
            if not due:
                return 0
            decisions = self._decide(prepared, due)
        self._store_decisions(active, prepared, decisions, due)
        return len(due)

    def _decide(self, prepared: "_Preparation", due: list[str]) -> list[Decision]:
        try:
            return prepared.decide(due)
        except Exception:
            if len(due) == 1:
                # One broken record must not stop the factory; it is looked at again in a while.
                _log.exception("could not decide about %s; parked for %d s", due[0], PARKED_S)
                self._memory.park(due[0], prepared.now + PARKED_S)
                return []
        return [decision for subject in due for decision in self._decide(prepared, [subject])]

    def _store_decisions(
        self, active: Active, prepared: "_Preparation", decisions: list[Decision], due: list[str]
    ) -> None:
        reasons = self._memory.reasons
        news = [item for item in decisions if any(is_news(action, reasons) for action in item.actions)]
        if news:
            cycle = _to_cycle(news, prepared)
            try:
                has_held_jobs = self._store.change(lambda change: _commit(change, active, cycle))
            except StorageError:
                self._memory.add(due)
                raise
            if has_held_jobs:
                self._store.when_durable(release_held)
        for decision in decisions:
            self._remember(prepared, decision)

    def _remember(self, prepared: "_Preparation", decision: Decision) -> None:
        """Let a subject that has to wait do so, and look again at one that acted."""
        key = decision.subject.key
        waits = [action for action in decision.actions if action.kind is ActionKind.WAIT]
        if not waits:
            self._memory.reasons.pop(key, None)
            self._memory.add([key])
            return
        self._memory.reasons[key] = waits[0].reason
        if prepared.has_ended(key):
            self._memory.forget(key)
        else:
            self._memory.wait(decision.subject, prepared.rows.get(key), prepared.candidate(key), waits[0])


class _Preparation:
    """Everything read for one cycle, inside one read transaction."""

    def __init__(self, connection: sqlite3.Connection, active: Active, memory: Memory, now: float) -> None:
        self.now = now
        self.rows: dict[str, SubjectRow] = {}
        self._connection = connection
        self._active = active
        self._memory = memory
        self._used = memory.pools.used()
        self._jobs: dict[str, list[sqlite3.Row]] = {}
        fleet = read_fleet(connection, active.configuration, now)
        limits = all_limits(fleet)
        self._limits = {
            f"{LIMIT}/{name}": Fact(limit.value, observed_at=now, reason=limit.reason)
            for name, limit in limits.items()
        }
        self._offers = Offers(
            fleet,
            {name: limit.value for name, limit in limits.items()},
            active.policy,
            read_recent(connection, now, active.policy.cache_ttl_minutes),
        )
        self._places: dict[str, int] = {}
        bases = select_facts(connection, [f"project/{name}/base.commit" for name in self._projects()])
        self._bases = {key.split("/")[1] for key in bases}

    def decide(self, due: Sequence[str]) -> list[Decision]:
        self.rows = {**self.rows, **select_subjects(self._connection, due)}
        self._jobs |= select_jobs(self._connection, due)
        items = [self._describe(key) for key in due if key in self.rows or self._is_watched(key)]
        ordered = in_turn(items, self._used, {name: item.weight for name, item in self._projects().items()})
        reader = FactReader(
            connection=self._connection,
            configuration=self._active.configuration,
            flows=self._active.flows,
            states=self._active.states,
            train=self._active.train,
            now=self.now,
            has_waiting=lambda: len(self._memory.waiting) > 0,
            rows=dict(self.rows),
        )
        wanted: set[str] = set()
        for item in ordered:
            prefix = f"{item.subject.key}/"
            wanted |= {key for key in required_facts(item.flow, item.subject) if key.startswith(prefix)}
        facts = {**self._limits, **reader.collect(wanted)}
        positioned = [self._describe(item.subject.key, position) for position, item in enumerate(ordered)]
        return decide_in_order(positioned, facts, self._offer, self._used, self.now)

    def candidate(self, key: str) -> Candidate:
        row = self.rows.get(key)
        if row is None:
            return Candidate(key, self._active.project_of(key), self.now, in_progress=True)
        is_new = row.stage == self._flow(key).subjects[row.kind].initial and row.kind == "request"
        return Candidate(key, row.project, row.since, row.priority, row.round > 1, not is_new)

    def has_ended(self, key: str) -> bool:
        row = self.rows.get(key)
        return row is not None and self._flow(key).subjects[row.kind].stages[row.stage].ended

    def project_of(self, key: str) -> str:
        row = self.rows.get(key)
        return row.project if row else self._active.project_of(key)

    def shares(self) -> dict[str, Share]:
        return {
            name: Share(self._used.get(f"project:{name}", 0), project.weight)
            for name, project in self._projects().items()
        }

    def can_place(self, waiter: Waiter) -> bool:
        """Tell whether it is worth asking a waiting subject: its areas are free and its offers have room.

        Counts down, so that one free place wakes two subjects and not everybody who could use it.
        """
        if any(self._used.get(area, 0) for area in waiter.areas):
            return False
        for pool in waiter.pools:
            if pool not in self._places:
                offers = self._group_offer(pool)
                self._places[pool] = 2 * self._offers.count_places(offers, self._used)
            if self._places[pool] > 0:
                self._places[pool] -= 1
                return True
        return False

    def _projects(self) -> Mapping[str, Project]:
        return self._active.configuration.projects

    def _flow(self, key: str) -> Flow:
        return self._active.flows[self.project_of(key)]

    def _is_watched(self, key: str) -> bool:
        kind = key.partition("/")[0]
        project = self._active.project_of(key) if kind not in ("request", "batch") else ""
        return project in self._active.flows

    def _describe(self, key: str, position: int = 0) -> Due:
        row = self.rows.get(key)
        if row:
            subject = row.to_subject(self._jobs[key], position)
        else:
            subject = watched_subject(key, self.project_of(key), self._jobs[key])
        return Due(subject, self._flow(key), self.candidate(key))

    def _offer(self, key: str, job: str, used: Mapping[str, int]) -> Fact:
        row = self.rows[key]
        return self._offer_to(row.project, job, used, lambda: describe_task(row, job, self._jobs[key]))

    def _group_offer(self, pool: str) -> Fact:
        """Return what is offered to any subject that waits for `offers/<job>/<project>/<profile>`."""
        _, job, project, profile = pool.split("/", 3)
        return self._offer_to(project, job, self._used, lambda: Task("", project, profile, job))

    def _offer_to(
        self, project: str, job: str, used: Mapping[str, int], describe: Callable[[], Task]
    ) -> Fact:
        if project not in self._bases:
            # Without it nobody can say what the work starts from, and the try would fail at once.
            return Fact(
                [], observed_at=self.now, reason=f"no machine reported the base commit of {project} yet"
            )
        if (project, job) in self._active.command_jobs:
            return self._offers.for_command(self._active.configuration.projects[project], job, used)
        return self._offers.for_agent(describe(), used)


def _commit(change: Change, active: Active, cycle: Cycle) -> bool:
    active.ledger.commit(change, cycle)
    return change.has_held_jobs


def _to_cycle(decisions: Sequence[Decision], prepared: _Preparation) -> Cycle:
    actions = [action for decision in decisions for action in decision.actions]
    entries = [
        {
            "project": prepared.project_of(decision.subject.key),
            "flow": decision.flow_hash,
            "subject": decision.subject,
            "reserved": decision.reserved,
            "facts": decision.facts,
            "actions": decision.actions,
        }
        for decision in decisions
    ]
    projects = {decision.subject.key: prepared.project_of(decision.subject.key) for decision in decisions}
    return Cycle(prepared.now, encode({"now": prepared.now, "decisions": entries}), actions, projects)

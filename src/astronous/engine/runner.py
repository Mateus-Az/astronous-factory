"""Runs the engine: collects facts, decides, records, performs. Holds no rule; those are in the flow.

Everything it touches comes in through `Ports`. Only one runner may work on a database: hold an exclusive lock on the
factory's home while it exists, and use it from one thread.
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace

from astronous.common.clock import Clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.engine.actions import Action, ActionKind, Outcome, OutcomeStatus
from astronous.engine.decide import decide
from astronous.engine.facts import LIMIT, OFFERS, Fact, FactStatus
from astronous.engine.flow import WATCHING, Flow
from astronous.engine.journal import CycleRecord
from astronous.engine.ports import Executor, Journal, Ports
from astronous.engine.schedule import Schedule
from astronous.engine.situation import required_facts, required_limits, subject_facts
from astronous.engine.steps import key_of_stop
from astronous.engine.subjects import State

_INSISTED = frozenset({ActionKind.STOP_WORK, ActionKind.ASK_PERSON, ActionKind.NOTIFY, ActionKind.ALERT})


class Runner:
    def __init__(self, flow: Flow, journal: Journal, ports: Ports, clock: Clock) -> None:
        """Make every open subject due, because what changed while the engine was stopped is not known.

        Raises:
            ConfigError: A kind of action is active and nothing can perform it.
        """
        _require_executors(flow, journal.active, ports)
        self._flow = flow
        self._journal = journal
        self._ports = ports
        self._clock = clock
        self._schedule = Schedule()
        self._unsettled_since: dict[str, float] = {}
        self._schedule.add(sorted(ports.subjects.open_keys()))

    def cycle(self) -> tuple[Action, ...]:
        """Look once at the subjects that are due and return what was decided about them."""
        now = self._clock()
        self._settle(now)
        due = self._schedule.due(now, self._flow.limits.subjects_per_cycle)
        try:
            return self._decide(due, now) if due else ()
        except BaseException:
            # Whatever stopped the cycle, nobody else would remember these subjects.
            self._schedule.add(due)
            raise

    def _decide(self, due: Sequence[str], now: float) -> tuple[Action, ...]:
        state = self._journal.attach(self._ports.subjects.load(due))
        facts = self._collect(state, now)
        actions = decide(self._flow, state, facts, now)
        ordered = self._journal.commit(CycleRecord(self._flow, now, state, facts, actions))
        self._plan_next(state, actions, now)
        for action in ordered:
            self._schedule.taken(_uses(action))
            self.report(self._perform(action))
        return tuple(actions)

    def report(self, outcome: Outcome) -> bool:
        """Receive how an order ended, from an executor or from a worker.

        Returns:
            False when the order is no longer open. The answer is recorded and changes nothing.
        """
        closed = self._journal.close(replace(outcome, reason=self._ports.mask(outcome.reason)))
        if not closed:
            return False
        if outcome.status is OutcomeStatus.UNKNOWN:
            self._unsettled_since[outcome.key] = self._clock()
        self._schedule.freed(closed.freed)
        self._schedule.add([closed.subject, *sorted(outcome.touched)])
        return True

    def changed(self, fact_keys: Iterable[str]) -> None:
        """Receive the keys of facts whose source changed."""
        self._schedule.changed(fact_keys)

    def wake(self, subjects: Iterable[str]) -> None:
        """Receive new subjects, or ones that somebody moved outside the engine."""
        self._schedule.add(sorted(subjects))

    def renew(self, machine: str, lease_until: float) -> int:
        """Receive the heartbeat of a machine, which covers all its work."""
        return self._journal.renew(machine, lease_until)

    def _settle(self, now: float) -> None:
        """Find out what became of the orders nobody confirmed, before ordering anything new."""
        for action in self._journal.unsettled():
            since = self._unsettled_since.get(action.key, -math.inf)
            if abs(now - since) < self._flow.limits.retry_first:
                continue
            self._unsettled_since.pop(action.key, None)
            self.report(self._find(action) or self._perform_late(action))

    def _perform_late(self, action: Action) -> Outcome:
        """Perform an order that waited, unless what it was about changed or somebody asked to stop it."""
        if action.kind in (ActionKind.MERGE, ActionKind.CLOSE_WORK, ActionKind.CLEAN_UP):
            # An approval, a base, a lease or an owner may have changed meanwhile, so the rule is read again.
            return Outcome(action.key, OutcomeStatus.STALE, self._clock(), "interrupted; decided again")
        if action.kind is ActionKind.MOVE:
            return self._perform(action)
        try:
            subjects = self._journal.attach(self._ports.subjects.load([action.subject])).subjects
        except Exception as error:
            return Outcome(action.key, OutcomeStatus.UNKNOWN, self._clock(), f"cannot tell: {error}")
        if not any(subject.entry in (action.entry, action.entry + bool(action.to)) for subject in subjects):
            reason = f"{action.subject} left the stage before this happened"
            return Outcome(action.key, OutcomeStatus.STALE, self._clock(), reason)
        if key_of_stop(action) in subjects[0].issued:
            return Outcome(action.key, OutcomeStatus.FAILED, self._clock(), "stopped before it started")
        return self._perform(action)

    def _find(self, action: Action) -> Outcome | None:
        if action.kind is ActionKind.CLOSE_WORK:
            return None
        try:
            return self._executor(action).find(action)
        except Exception as error:
            return Outcome(action.key, OutcomeStatus.UNKNOWN, self._clock(), f"cannot tell: {error}")

    def _perform(self, action: Action) -> Outcome:
        if action.kind is ActionKind.CLOSE_WORK:
            self.report(
                Outcome(str(action.arguments["work"]), OutcomeStatus.LOST, self._clock(), action.reason)
            )
            return Outcome(action.key, OutcomeStatus.DONE, self._clock())
        if action.to and action.kind is not ActionKind.MOVE:
            moved = self._move_first(action)
            if moved.status is not OutcomeStatus.DONE:
                return moved
        outcome = self._attempt(action, lambda: self._executor(action).perform(action))
        return outcome or Outcome(
            action.key, OutcomeStatus.UNKNOWN, self._clock(), "the executor said nothing"
        )

    def _move_first(self, action: Action) -> Outcome:
        mover = self._ports.movers[action.subject.partition("/")[0]]
        outcome = self._attempt(action, lambda: mover.find(action) or mover.perform(action))
        return outcome or Outcome(action.key, OutcomeStatus.UNKNOWN, self._clock())

    def _attempt(self, action: Action, call: Callable[[], Outcome | None]) -> Outcome | None:
        try:
            return call()
        except AstronousError as error:
            # A message or a stop is ordered only once, so one that failed stays open and is tried again.
            status = OutcomeStatus.UNKNOWN if action.kind in _INSISTED else OutcomeStatus.FAILED
            return Outcome(action.key, status, self._clock(), str(error))
        except Exception as error:
            # A defect in one executor must not stop the others, and nobody knows how far it went.
            return Outcome(
                action.key, OutcomeStatus.UNKNOWN, self._clock(), f"{type(error).__name__}: {error}"
            )

    def _executor(self, action: Action) -> Executor:
        if action.kind is ActionKind.MOVE:
            return self._ports.movers[action.subject.partition("/")[0]]
        return self._ports.executors[action.kind]

    def _plan_next(self, state: State, actions: Sequence[Action], now: float) -> None:
        waits = {action.subject: action for action in actions if action.kind is ActionKind.WAIT}
        for subject in state.subjects:
            # Without a wait there is an order. Its outcome wakes the subject; when it is only observed, time does.
            watching = Action(
                key="",
                kind=ActionKind.WAIT,
                subject=subject.key,
                rule="",
                check_at=now + self._flow.limits.recheck,
                wake_on=subject_facts(self._flow, subject),
            )
            self._schedule.wait(subject, waits.get(subject.key, watching))

    def _collect(self, state: State, now: float) -> dict[str, Fact]:
        keys = {key for subject in state.subjects for key in required_facts(self._flow, subject)}
        facts = self._ask(keys, now)
        return facts | self._ask(required_limits(facts), now)

    def _ask(self, keys: Iterable[str], now: float) -> dict[str, Fact]:
        by_collector: dict[str, list[str]] = {}
        for key in sorted(keys):
            by_collector.setdefault(self._flow.facts[_fact_name(key)].collector, []).append(key)
        facts: dict[str, Fact] = {}
        for name, wanted in by_collector.items():
            facts |= self._ask_one(name, wanted, now)
        return {key: replace(fact, reason=self._ports.mask(fact.reason)) for key, fact in facts.items()}

    def _ask_one(self, name: str, keys: Sequence[str], now: float) -> dict[str, Fact]:
        """Ask one collector; what it cannot answer is unknown, and the other collectors go on."""
        reason = f"collector {name} did not answer"
        found: Mapping[str, Fact] = {}
        if name not in self._ports.collectors:
            reason = f"there is no collector {name}"
        else:
            try:
                found = dict(self._ports.collectors[name].collect(keys, now))
            except Exception as error:
                reason = f"collector {name} failed: {error}"
        unknown = Fact(status=FactStatus.UNKNOWN, observed_at=now, reason=reason)
        return {key: found.get(key, unknown) for key in keys}


def _require_executors(flow: Flow, active: frozenset[ActionKind], ports: Ports) -> None:
    missing = set(active) - set(ports.executors) - {ActionKind.MOVE, ActionKind.CLOSE_WORK, ActionKind.WAIT}
    if missing:
        raise ConfigError(
            f"engine: no executor for {', '.join(sorted(missing))}; add one or do not activate it"
        )
    staged = {kind for kind, subject in flow.subjects.items() if WATCHING not in subject.stages}
    if ActionKind.MOVE in active and staged - set(ports.movers):
        raise ConfigError(f"engine: nothing moves {', '.join(sorted(staged - set(ports.movers)))}")


def _fact_name(key: str) -> str:
    first = key.partition("/")[0]
    return first if first in (OFFERS, LIMIT) else key.rpartition("/")[2]


def _uses(action: Action) -> dict[str, int]:
    uses = action.arguments.get("uses")
    if not isinstance(uses, Mapping):
        return {}
    return {resource: count for resource, count in uses.items() if isinstance(count, int)}

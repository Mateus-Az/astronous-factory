"""What was ordered and how it ended, in the coordinator's SQLite. Nothing happens before it is written here.

It also answers who is working, because an order without an end is open work. It decides and executes nothing;
`history` reads the past back.
"""

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from astronous.common.errors import ConfigError
from astronous.engine.actions import PLACED, RETRIED, Action, ActionKind, Outcome, OutcomeStatus
from astronous.engine.database import create_tables, record_flow, transaction
from astronous.engine.decide import DECISION_VERSION
from astronous.engine.facts import Fact
from astronous.engine.flow import Flow
from astronous.engine.orders import Job
from astronous.engine.records import decode_action, encode
from astronous.engine.subjects import State, Subject, Work, WorkStatus

_OPEN = "mode = 'active' AND status IN ('ordered', 'started')"
_ORDERED = "ordered"
"""Written, and not yet confirmed as launched or done."""
_END = {
    OutcomeStatus.DONE: WorkStatus.FINISHED,
    OutcomeStatus.FAILED: WorkStatus.FAILED,
    OutcomeStatus.LOST: WorkStatus.LOST,
}


class Mode(StrEnum):
    OBSERVE = "observe"
    ACTIVE = "active"


@dataclass(frozen=True)
class CycleRecord:
    """One call of `decide`, with everything needed to repeat it."""

    flow: Flow
    now: float
    state: State
    facts: Mapping[str, Fact]
    actions: Sequence[Action]


@dataclass(frozen=True)
class Closed:
    """An order that just changed, and the places it gave back."""

    subject: str
    freed: Mapping[str, int]


class SqliteJournal:
    """One per database, used by the one thread that writes it."""

    def __init__(self, connection: sqlite3.Connection, active: frozenset[ActionKind]) -> None:
        """Prepare the tables.

        Args:
            connection: The coordinator's connection.
            active: The kinds of action that really happen. The others are only recorded, as in observe mode.

        Raises:
            ConfigError: Agents could be started but not moved or stopped.
        """
        needed = {ActionKind.MOVE, ActionKind.STOP_WORK}
        if active & PLACED and not needed <= active:
            raise ConfigError(
                f"engine: starting work also needs {', '.join(sorted(needed - active))} to be active"
            )
        self._connection = connection
        self.active = active
        create_tables(connection)

    def attach(self, subjects: Iterable[Subject]) -> State:
        """Add to each subject what was ordered for it, and count what the open work of everybody uses."""
        by_key = {subject.key: subject for subject in subjects}
        work: dict[str, list[Work]] = {key: [] for key in by_key}
        issued: dict[str, set[str]] = {key: set() for key in by_key}
        query = """SELECT subject, key, kind, status, offer, lease_until, ended_at, not_before, session, reason
            FROM engine_orders WHERE subject IN (SELECT value FROM json_each(?)) AND mode = 'active'
            AND status != 'stale' ORDER BY key"""
        for subject, key, kind, *details in self._connection.execute(query, (json.dumps(sorted(by_key)),)):
            found = _read_work(subject, key, details)
            if found.entry < by_key[subject].entry and found.status is not WorkStatus.OPEN:
                continue
            issued[subject].add(key)
            if kind in RETRIED:
                work[subject].append(found)
        attached = (
            replace(subject, work=tuple(work[key]), issued=frozenset(issued[key]))
            for key, subject in by_key.items()
        )
        return State(tuple(sorted(attached, key=lambda subject: subject.order)), self._reserved())

    def commit(self, cycle: CycleRecord) -> tuple[Action, ...]:
        """Write a decision in one transaction and return the actions that must now be performed.

        An action already ordered is not returned again. A wait is written only when its reason changed, and a
        decision that brings nothing new leaves no record.
        """
        with transaction(self._connection):
            new = [action for action in cycle.actions if self._record(action)]
            if new:
                number = self._record_cycle(cycle)
                rows = [
                    (number, self._mode(action), action.subject, action.key, encode(action)) for action in new
                ]
                self._connection.executemany(
                    "INSERT INTO engine_decisions (cycle, mode, subject, key, action) VALUES (?, ?, ?, ?, ?)",
                    rows,
                )
        return tuple(
            action
            for action in new
            if action.kind is not ActionKind.WAIT and self._mode(action) is Mode.ACTIVE
        )

    def close(self, outcome: Outcome) -> Closed | None:
        """Record how an action ended, or that its work started.

        Returns:
            What changed, or None when the order is not open: the answer came too late and changes nothing.
        """
        with transaction(self._connection):
            row = self._connection.execute(
                f"SELECT subject, uses FROM engine_orders WHERE key = ? AND {_OPEN}", (outcome.key,)
            ).fetchone()
            self._connection.execute(
                "INSERT INTO engine_outcomes (key, accepted, outcome) VALUES (?, ?, ?)",
                (outcome.key, row is not None, encode(outcome)),
            )
            if row is None:
                return None
            self._update(outcome)
        ended = outcome.status not in (OutcomeStatus.STARTED, OutcomeStatus.UNKNOWN)
        return Closed(row[0], json.loads(row[1]) if ended else {})

    def unsettled(self) -> tuple[Action, ...]:
        """Return the orders nobody confirmed: after a crash, they may or may not have happened."""
        query = f"SELECT action FROM engine_orders WHERE {_OPEN} AND status = '{_ORDERED}' ORDER BY rowid"
        actions = (decode_action(action) for (action,) in self._connection.execute(query))
        return tuple(action for action in actions if self._mode(action) is Mode.ACTIVE)

    def renew(self, machine: str, lease_until: float) -> int:
        """Extend every lease of a machine with a single write; return how many there were."""
        query = f"""UPDATE engine_orders SET lease_until = max(lease_until, ?)
            WHERE machine = ? AND {_OPEN} AND status = 'started'"""
        with transaction(self._connection):
            return self._connection.execute(query, (lease_until, machine)).rowcount

    def _mode(self, action: Action) -> Mode:
        if action.kind is ActionKind.CLOSE_WORK:
            return Mode.ACTIVE
        needed = {action.kind, ActionKind.MOVE} if action.to else {action.kind}
        is_active = self.active if action.kind is ActionKind.WAIT else needed <= self.active
        return Mode.ACTIVE if is_active else Mode.OBSERVE

    def _record(self, action: Action) -> bool:
        """Write an order or a wait; return False when there is nothing new in it."""
        if action.kind is ActionKind.WAIT:
            query = """INSERT INTO engine_waits VALUES (?, ?) ON CONFLICT (subject)
                DO UPDATE SET reason = excluded.reason WHERE reason != excluded.reason"""
            return self._connection.execute(query, (action.subject, action.reason)).rowcount == 1
        offer = action.arguments.get("offer")
        place = offer if isinstance(offer, Mapping) else {}
        values = (
            self._mode(action),
            action.key,
            action.subject,
            action.kind,
            encode(action),
            _ORDERED,
            str(place.get("machine", "")),
            str(place.get("id", "")),
            encode(action.arguments.get("uses", {})),
        )
        # A stale order did not happen, so the same key may be ordered again.
        query = """INSERT INTO engine_orders (mode, key, subject, kind, action, status, machine, offer, uses)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (mode, key) DO UPDATE SET
            action = excluded.action, status = excluded.status, machine = excluded.machine,
            offer = excluded.offer, uses = excluded.uses WHERE status = 'stale'"""
        is_new = self._connection.execute(query, values).rowcount == 1
        if is_new:
            self._connection.execute("DELETE FROM engine_waits WHERE subject = ?", (action.subject,))
        return is_new

    def _record_cycle(self, cycle: CycleRecord) -> int:
        record_flow(self._connection, cycle.flow)
        values = (
            cycle.now,
            cycle.flow.hash,
            DECISION_VERSION,
            encode(cycle.state),
            encode(cycle.facts),
            encode(cycle.actions),
        )
        query = """INSERT INTO engine_cycles (at, flow_hash, version, state, facts, actions)
            VALUES (?, ?, ?, ?, ?, ?)"""
        return int(self._connection.execute(query, values).lastrowid or 0)

    def _update(self, outcome: Outcome) -> None:
        if outcome.status is OutcomeStatus.UNKNOWN:
            return
        status = _END.get(outcome.status, outcome.status)
        ended_at = 0.0 if outcome.status is OutcomeStatus.STARTED else outcome.at
        self._connection.execute(
            f"""UPDATE engine_orders SET status = ?, ended_at = ?, not_before = ?, reason = ?,
            lease_until = max(lease_until, ?), session = coalesce(nullif(?, ''), session)
            WHERE key = ? AND {_OPEN}""",
            (
                status,
                ended_at,
                outcome.not_before,
                outcome.reason,
                outcome.lease_until,
                outcome.session,
                outcome.key,
            ),
        )

    def _reserved(self) -> dict[str, int]:
        reserved: dict[str, int] = {}
        query = f"SELECT uses FROM engine_orders WHERE {_OPEN} AND uses != '{{}}'"
        for (uses,) in self._connection.execute(query):
            for resource, count in json.loads(uses).items():
                reserved[resource] = reserved.get(resource, 0) + count
        return reserved


def _read_work(subject: str, key: str, details: Sequence[str | float]) -> Work:
    job, number = Job.parse(subject, key)
    status, offer, lease_until, ended_at, not_before, session, reason = details
    ended = {str(value): value for value in _END.values()}
    return Work(
        key=key,
        slot=job.slot,
        entry=job.entry,
        basis=job.basis,
        number=number,
        status=ended.get(str(status), WorkStatus.OPEN),
        offer=str(offer),
        lease_until=float(lease_until),
        ended_at=float(ended_at),
        not_before=float(not_before),
        session=str(session),
        reason=str(reason),
    )

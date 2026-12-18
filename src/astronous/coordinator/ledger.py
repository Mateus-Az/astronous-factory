"""Writes one cycle of decisions, with everything they order, in a single transaction.

The engine chose the actions; this module only makes them true. Because the record, the moves and the jobs are
stored together, a crash leaves all of them or none, and nothing has to be repaired afterwards.
"""

import json
import sqlite3
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from astronous.common.errors import StateError
from astronous.config.model import Configuration
from astronous.coordinator import batches, people, self_approval
from astronous.coordinator.briefing import read_briefing
from astronous.coordinator.jobs import close_job
from astronous.coordinator.moves import Mover
from astronous.coordinator.nearness import find_near
from astronous.coordinator.orders import (
    HELD,
    Order,
    choose_machine,
    describe_command,
    describe_switch,
    exists,
    find_session,
    insert_job,
    read_base,
)
from astronous.coordinator.rows import SubjectRow, dump, select_subjects
from astronous.coordinator.slices import PLANNER, describe_limits
from astronous.coordinator.snapshot import read_fleet
from astronous.coordinator.specs import Assignment, build_spec
from astronous.coordinator.store import Change
from astronous.engine.actions import Action, ActionKind
from astronous.engine.flow import Flow
from astronous.engine.state.settings import Settings

STALE = "stale"
"""Outcome of an action whose subject changed after it was read: nothing was done and it is looked at again."""
_JOBS = frozenset({ActionKind.START_AGENT, ActionKind.RUN, ActionKind.MERGE, ActionKind.CLEAN_UP})
_UNMARKED = _JOBS | {ActionKind.MOVE, ActionKind.WAIT}
"""Jobs have their own row, and a move shows in its subject."""


@dataclass(frozen=True)
class Cycle:
    now: float
    record: str
    """What was known, as JSON, so that the decisions can be repeated and explained."""
    actions: Sequence[Action]
    projects: Mapping[str, str]
    """Subject to its project."""


@dataclass(frozen=True)
class Ledger:
    configuration: Configuration
    flows: Mapping[str, Flow]
    """Project to its active flow."""
    states: Mapping[str, Settings]
    """Project to the guard of its requests."""
    _handlers: Mapping[ActionKind, Callable[[Order], str]] = field(init=False)

    def __post_init__(self) -> None:
        handlers = {
            ActionKind.MOVE: self._move,
            ActionKind.STOP_WORK: _stop_work,
            ActionKind.CLOSE_WORK: self._close_work,
            ActionKind.CREATE_BATCH: self._create_batch,
            ActionKind.ASK_PERSON: self._ask_person,
            ActionKind.NOTIFY: self._notify,
            ActionKind.ALERT: lambda order: "done",
            ActionKind.WAIT: lambda order: "waiting",
            **dict.fromkeys(_JOBS, self._order_job),
        }
        object.__setattr__(self, "_handlers", handlers)

    def commit(self, change: Change, cycle: Cycle) -> dict[str, str]:
        """Carry out the actions in order; return the outcome of each by its key."""
        blob = zlib.compress(cycle.record.encode(), 1)
        query = "INSERT INTO journal (at, mode, record) VALUES (?, 'active', ?)"
        number = change.connection.execute(query, (cycle.now, blob)).lastrowid or 0
        outcomes = {}
        for position, action in enumerate(cycle.actions):
            order = Order(change, action, cycle.projects[action.subject], (number << 16) + position)
            outcomes[action.key] = self._carry_out(order)
        rows = [
            (
                action.subject,
                number,
                action.key,
                action.rule,
                action.reason,
                outcomes[action.key],
                dump(action.facts),
            )
            for action in cycle.actions
        ]
        change.connection.executemany("INSERT OR REPLACE INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        return outcomes

    def _carry_out(self, order: Order) -> str:
        action, change = order.action, order.change
        if action.kind is not ActionKind.WAIT and exists(change.connection, action.key):
            return "already done"
        if action.version:
            order.row = select_subjects(change.connection, [action.subject]).get(action.subject)
            if not order.row or order.row.version != action.version:
                change.due.add(action.subject)
                return STALE
        change.connection.execute("SAVEPOINT action")
        try:
            outcome = self._handlers[action.kind](order)
            if action.kind not in _UNMARKED and outcome != STALE:
                # The engine finds its key and does not order it again.
                insert_job(order, "finished", ended_at=change.now)
        except StateError as error:
            change.connection.execute("ROLLBACK TO action")
            insert_job(order, "failed", reason=str(error), ended_at=change.now)
            change.due.add(action.subject)
            outcome = f"failed: {error}"
        change.connection.execute("RELEASE action")
        return outcome

    def _move(self, order: Order) -> str:
        assert order.row
        mover = Mover(self.states[order.project], self.flows[order.project])
        mover.move(order.change, order.row, order.action)
        return "done"

    def _order_job(self, order: Order) -> str:
        action, connection = order.action, order.change.connection
        offer = action.arguments.get("offer")
        machine = (
            str(offer["machine"])
            if isinstance(offer, Mapping)
            else choose_machine(order, read_fleet(connection, self.configuration, order.change.now))
        )
        if action.to:
            self._move(order)
            order.row = select_subjects(connection, [action.subject])[action.subject]
        project = self.configuration.projects[order.project]
        base = read_base(connection, order.project)
        session = find_session(connection, action, self.configuration.adapters)
        switch = describe_switch(connection, action)
        briefing = read_briefing(
            connection, action, order.row, goes_on=bool(session), restricted=bool(project.accounts)
        )
        flow = self.flows[order.project]
        if messages := factory_messages(connection, self.configuration, flow, action, order.row):
            briefing["messages"] = messages
        assignment = Assignment(action, order.row, project, flow, base, session, briefing)
        spec = build_spec(self.configuration, assignment)
        adapter = self.configuration.adapters.get(str(spec.get("adapter", "")))
        command = describe_command(offer, spec, adapter)
        is_merge = action.kind is ActionKind.MERGE
        insert_job(order, "queued", spec=dump(spec), machine=machine, not_before=HELD if is_merge else 0.0)
        uses = action.arguments.get("uses")
        order.change.taken[action.key] = dict(uses) if isinstance(uses, Mapping) else {}  # type: ignore[arg-type]
        holds = action.arguments.get("holds")
        if isinstance(holds, Mapping):
            order.change.taken[action.subject] = dict(holds)  # type: ignore[arg-type]
        order.change.machines.add(machine)
        order.change.has_held_jobs |= is_merge
        order.change.due.add(action.subject)
        return f"queued on {machine}{switch}{command}"

    def _close_work(self, order: Order) -> str:
        """Give up on work whose machine is gone, unless it came back since the decision."""
        key = str(order.action.arguments["work"])
        grace = self.flows[order.project].limits.lease_grace
        query = "SELECT lease_until FROM machines WHERE id = (SELECT machine FROM jobs WHERE key = ?)"
        machine = order.change.connection.execute(query, (key,)).fetchone()
        if machine and machine["lease_until"] + grace > order.change.now:
            order.change.due.add(order.action.subject)
            return STALE
        close_job(order.change, key, "lost", "lost", order.action.reason)
        return "done"

    def _create_batch(self, order: Order) -> str:
        flow = self.flows[order.project]
        batch = batches.create_batch(order.change, order.project, flow, order.action)
        return f"created {batch}"

    def _ask_person(self, order: Order) -> str:
        flow = self.flows[order.project]
        people.ask(order.change, flow, order.action, order.row)
        project = self.configuration.projects.get(order.project)
        if not (project and project.approves_itself):
            return self_approval.ASKED
        return self_approval.approve_if_proven(order.change, flow, order.action)

    def _notify(self, order: Order) -> str:
        return f"sent {people.notify(order.change, order.action)} message(s)"


def factory_messages(
    connection: sqlite3.Connection,
    configuration: Configuration,
    flow: Flow,
    action: Action,
    row: SubjectRow | None,
) -> list[str]:
    """Return what the factory itself has to say to an agent; a reviewer judges the change and nothing else."""
    if action.kind is not ActionKind.START_AGENT or not row or action.arguments.get("item"):
        return []
    if action.arguments["job"] == PLANNER:
        return [describe_limits(configuration.rules.get("decomposer"))]
    return find_near(connection, row, flow)


def _stop_work(order: Order) -> str:
    """Ask the worker to stop; what nobody took yet ends at once."""
    key = str(order.action.arguments["work"])
    row = order.change.connection.execute("SELECT status, machine FROM jobs WHERE key = ?", (key,)).fetchone()
    if row["status"] == "queued":
        close_job(order.change, key, "failed", "stopped", order.action.reason)
    else:
        query = "UPDATE jobs SET stop_reason = ? WHERE key = ?"
        order.change.connection.execute(query, (order.action.reason or order.action.rule, key))
    return "done"


def read_record(connection: sqlite3.Connection, number: int) -> dict[str, Any]:
    """Return what a cycle knew when it decided."""
    row = connection.execute("SELECT record FROM journal WHERE id = ?", (number,)).fetchone()
    found: dict[str, Any] = json.loads(zlib.decompress(row["record"]))
    return found


def with_reworks(settings: Settings, flow: Flow) -> Settings:
    """Give the guard the same limit as the flow, or the two could disagree about where a request goes."""
    return replace(settings, max_reworks=flow.limits.reworks)

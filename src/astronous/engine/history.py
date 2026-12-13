"""Reads the journal back: why a subject is where it is, and whether an old decision still comes out the same."""

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass

from astronous.common.errors import StateError
from astronous.engine.actions import Action, Outcome, OutcomeStatus
from astronous.engine.decide import decide
from astronous.engine.flow_parser import parse_flow
from astronous.engine.journal import Mode
from astronous.engine.records import decode_action, decode_facts, decode_state, encode


@dataclass(frozen=True)
class Entry:
    """One line of the history of a subject."""

    at: float
    cycle: int
    mode: Mode
    action: Action
    outcomes: tuple[Outcome, ...]


@dataclass(frozen=True)
class Replay:
    recorded: str
    decided: str
    version: str
    """The engine version that took the decision; another version may decide differently."""

    @property
    def matches(self) -> bool:
        return self.recorded == self.decided


def explain(connection: sqlite3.Connection, subject: str) -> tuple[Entry, ...]:
    """Return every order and every change of wait of a subject, oldest first, with how each one ended."""
    query = """SELECT c.at, c.id, d.mode, d.action, d.key FROM engine_decisions d
        JOIN engine_cycles c ON c.id = d.cycle WHERE d.subject = ? ORDER BY d.id"""
    return tuple(
        Entry(at, cycle, Mode(mode), decode_action(action), tuple(_outcomes(connection, key)))
        for at, cycle, mode, action, key in connection.execute(query, (subject,)).fetchall()
    )


def replay(connection: sqlite3.Connection, cycle: int) -> Replay:
    """Decide again from a record, with the flow it used.

    Raises:
        StateError: There is no such cycle.
    """
    row = connection.execute(
        """SELECT f.source, c.at, c.state, c.facts, c.actions, c.version FROM engine_cycles c
        JOIN engine_flows f ON f.hash = c.flow_hash WHERE c.id = ?""",
        (cycle,),
    ).fetchone()
    if row is None:
        raise StateError(f"there is no cycle {cycle} in the journal; `explain` lists the cycles of a subject")
    source, at, state, facts, actions, version = row
    decided = decide(parse_flow(source), decode_state(state), decode_facts(facts), at)
    return Replay(actions, encode(decided), version)


def _outcomes(connection: sqlite3.Connection, key: str) -> Iterator[Outcome]:
    query = "SELECT outcome FROM engine_outcomes WHERE key = ? ORDER BY id"
    for (text,) in connection.execute(query, (key,)).fetchall():
        values = json.loads(text)
        status, touched = OutcomeStatus(values["status"]), tuple(values["touched"])
        yield Outcome(**{**values, "status": status, "touched": touched})

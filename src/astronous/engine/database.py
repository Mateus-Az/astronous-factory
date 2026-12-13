"""The engine's tables in the coordinator's SQLite. What they mean belongs to `journal`, `history` and `activation`."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from astronous.engine.flow import Flow

# engine_cycles, engine_decisions and engine_outcomes only grow; engine_orders holds the present situation.
# LIMIT: nothing is pruned; when the file becomes large, remove what is older than the oldest open request.
_TABLES = """
CREATE TABLE IF NOT EXISTS engine_flows (hash TEXT PRIMARY KEY, source TEXT NOT NULL, activated_at REAL);
CREATE TABLE IF NOT EXISTS engine_cycles (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, flow_hash TEXT NOT NULL, version TEXT NOT NULL,
  state TEXT NOT NULL, facts TEXT NOT NULL, actions TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS engine_decisions (
  id INTEGER PRIMARY KEY, cycle INTEGER NOT NULL, mode TEXT NOT NULL, subject TEXT NOT NULL,
  key TEXT NOT NULL, action TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS engine_decisions_subject ON engine_decisions (subject, id);
CREATE TABLE IF NOT EXISTS engine_outcomes (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL, accepted INTEGER NOT NULL, outcome TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS engine_outcomes_key ON engine_outcomes (key, id);
CREATE TABLE IF NOT EXISTS engine_waits (subject TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS engine_orders (
  mode TEXT NOT NULL, key TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL, action TEXT NOT NULL,
  status TEXT NOT NULL, machine TEXT NOT NULL, offer TEXT NOT NULL, uses TEXT NOT NULL,
  lease_until REAL NOT NULL DEFAULT 0, ended_at REAL NOT NULL DEFAULT 0, not_before REAL NOT NULL DEFAULT 0,
  session TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '', PRIMARY KEY (mode, key));
CREATE INDEX IF NOT EXISTS engine_orders_subject ON engine_orders (subject) WHERE mode = 'active';
CREATE INDEX IF NOT EXISTS engine_orders_open ON engine_orders (status, machine)
  WHERE mode = 'active' AND status IN ('ordered', 'started');
"""


def open_database(path: Path) -> sqlite3.Connection:
    """Open the database so that what was committed survives a power cut."""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """Write all or nothing, also inside a larger transaction and whatever the connection's own commit mode is."""
    connection.execute("SAVEPOINT engine")
    try:
        yield
        connection.execute("RELEASE engine")
    except BaseException:
        # A full disk already undid the transaction; undoing it again would hide that error behind another one.
        if connection.in_transaction:
            connection.execute("ROLLBACK TO engine")
            connection.execute("RELEASE engine")
        raise


def create_tables(connection: sqlite3.Connection) -> None:
    connection.executescript(_TABLES)


def record_flow(connection: sqlite3.Connection, flow: Flow) -> None:
    query = "INSERT OR IGNORE INTO engine_flows (hash, source) VALUES (?, ?)"
    connection.execute(query, (flow.hash, flow.source))

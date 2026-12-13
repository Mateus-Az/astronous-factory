"""Which flow the engine uses. A new or broken file changes nothing until a person activates it."""

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.engine.database import record_flow, transaction
from astronous.engine.facts import Fact
from astronous.engine.flow import Flow
from astronous.engine.flow_checks import check_flow, load_flow
from astronous.engine.flow_parser import parse_flow


def activate(
    connection: sqlite3.Connection, flow: Flow, in_use: Iterable[tuple[str, str]], at: float
) -> None:
    """Make a flow the one in use, on a person's command.

    Args:
        connection: A database the journal already prepared.
        flow: The new flow.
        in_use: Kind and stage of every open subject.
        at: Seconds since the epoch.

    Raises:
        ConfigError: The flow is not valid, or an open subject is in a stage that the flow does not have.
    """
    check_flow(flow)
    for kind, stage in sorted(set(in_use)):
        if kind not in flow.subjects or stage not in flow.subjects[kind].stages:
            raise ConfigError(
                f"the new flow has no {kind}.{stage}, where work is open; finish or move it first"
            )
    with transaction(connection):
        record_flow(connection, flow)
        connection.execute("UPDATE engine_flows SET activated_at = NULL")
        connection.execute("UPDATE engine_flows SET activated_at = ? WHERE hash = ?", (at, flow.hash))


def active_flow(connection: sqlite3.Connection) -> Flow | None:
    query = "SELECT source FROM engine_flows WHERE activated_at IS NOT NULL"
    row = connection.execute(query).fetchone()
    return parse_flow(row[0]) if row else None


class FlowFile:
    """Collects `flow.problem`: why the flow file is not the flow in use, or an empty text.

    The episode is the content of the file, so each different problem is told once.
    """

    def __init__(self, path: Path, active: Flow) -> None:
        self._path = path
        self._active = active

    def collect(self, keys: Sequence[str], now: float) -> Mapping[str, Fact]:
        basis, problem = self._inspect()
        return {key: Fact(problem, observed_at=now, basis=basis) for key in keys}

    def _inspect(self) -> tuple[str, str]:
        try:
            flow = load_flow(self._path)
        except ConfigError as error:
            return sha256(str(error).encode()).hexdigest(), f"{error}; the engine keeps the active flow"
        if flow.hash == self._active.hash:
            return flow.hash, ""
        return flow.hash, f"{self._path.name} changed; activate {flow.hash[:12]} or restore the file"

"""Which flow each project runs. A changed flow waits here until a person activates it."""

import sqlite3

from astronous.config.model import Configuration
from astronous.coordinator.errors import RefusalError, not_found
from astronous.coordinator.store import Change
from astronous.engine.flow import Flow
from astronous.engine.flow_parser import parse_flow


def read_active_flows(change: Change, configuration: Configuration) -> dict[str, Flow]:
    """Return project to flow: the one activated last, or the configured one for a project that never ran."""
    flows = {}
    for project in configuration.projects.values():
        configured = configuration.flows[project.flow]
        active = _read_meta(change.connection, f"flow/{project.name}")
        if not active:
            _set_active(change.connection, project.name, configured)
            active = configured.hash
        if active == configured.hash:
            flows[project.name] = configured
        else:
            flows[project.name] = read_flow(change.connection, active)
    return flows


def read_flow(connection: sqlite3.Connection, flow_hash: str) -> Flow:
    """Return a flow that was active once, also after its file changed."""
    return parse_flow(_read_meta(connection, f"flow_source/{flow_hash}"))


def activate_flow(change: Change, configuration: Configuration, flow_hash: str) -> list[str]:
    """Make a configured flow the active one of every project that names it; return those projects.

    Raises:
        RefusalError: No project has this flow, or an open subject is in a stage that it lacks.
    """
    found = {
        project.name: configuration.flows[project.flow]
        for project in configuration.projects.values()
        if configuration.flows[project.flow].hash == flow_hash
    }
    if not found:
        raise not_found(f"a project with the flow {flow_hash}")
    for project, flow in sorted(found.items()):
        _require_stages(change.connection, project, flow)
        _set_active(change.connection, project, flow)
    return sorted(found)


def _require_stages(connection: sqlite3.Connection, project: str, flow: Flow) -> None:
    query = "SELECT DISTINCT kind, stage FROM subjects WHERE project = ? AND ended = 0"
    lacking = [
        f"{row['kind']} {row['stage']}"
        for row in connection.execute(query, (project,))
        if row["stage"] not in flow.subjects[row["kind"]].stages
    ]
    if lacking:
        message = f"{project} has open work in {', '.join(sorted(lacking))}, which the new flow lacks"
        raise RefusalError(409, "stage_missing", message, "Keep these stages until they are empty")


def _set_active(connection: sqlite3.Connection, project: str, flow: Flow) -> None:
    rows = [(f"flow/{project}", flow.hash), (f"flow_source/{flow.hash}", flow.source)]
    connection.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", rows)


def _read_meta(connection: sqlite3.Connection, key: str) -> str:
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else ""

"""Creates and cancels requests. Checks what was asked, never whether it is a good idea."""

import fnmatch
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.config.model import Project
from astronous.coordinator.errors import RefusalError, invalid, not_found
from astronous.coordinator.rows import NUMBER, REQUEST, dump, select_subjects, store_fact
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.store import Change
from astronous.engine.facts import Fact
from astronous.engine.flow import Flow
from astronous.engine.state.model import Branch, Request, to_record

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
DEFAULT_PROFILE = "default"
MAX_PRIORITY = 1000


@dataclass(frozen=True)
class NewRequest:
    project: str
    title: str
    text: str
    done_when: str
    areas: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    priority: int = 0
    risk: str = ""
    request_id: str = ""


def parse_request(data: Mapping[str, Any]) -> NewRequest:
    """Read the body of a new request.

    Raises:
        RefusalError: A field is missing, unknown or has the wrong form.
    """
    unknown = sorted(set(data) - set(NewRequest.__dataclass_fields__))
    if unknown:
        raise invalid(f"unknown field {', '.join(unknown)}")
    for name in ("project", "title", "text", "done_when"):
        if not isinstance(data.get(name), str) or not data[name].strip():
            raise invalid(f"`{name}` must be a text that is not empty")
    priority = data.get("priority", 0)
    if isinstance(priority, bool) or not isinstance(priority, int) or abs(priority) > MAX_PRIORITY:
        raise invalid(f"`priority` must be a whole number from -{MAX_PRIORITY} to {MAX_PRIORITY}")
    request_id = data.get("request_id") or ""
    if request_id and not (isinstance(request_id, str) and _ID.fullmatch(request_id)):
        raise invalid("`request_id` may have up to 64 letters, digits, dots, hyphens and underscores")
    risk = data.get("risk") or ""
    if not isinstance(risk, str):
        raise invalid("`risk` must be a text")
    return NewRequest(
        project=data["project"],
        title=data["title"].strip(),
        text=data["text"],
        done_when=data["done_when"],
        areas=_names(data, "areas"),
        depends_on=tuple(name.removeprefix(f"{REQUEST}/") for name in _names(data, "depends_on")),
        priority=priority,
        risk=risk,
        request_id=request_id,
    )


def submit(runtime: Runtime, data: Mapping[str, Any]) -> tuple[str, bool]:
    """Check a new request against the configuration and store it; return its id and whether it is new.

    Raises:
        RefusalError: A field is wrong, the project or the risk is not known, or the queue is full.
    """
    new = parse_request(data)
    active = runtime.active
    project = active.configuration.projects.get(new.project)
    if not project:
        raise not_found(f"project {new.project}")
    if new.risk and new.risk not in active.policy.risk_levels:
        raise invalid(
            f"the risk {new.risk!r} is not known", f"Use one of {', '.join(active.policy.risk_levels)}"
        )
    limit = active.configuration.factory.queued_requests
    flow = active.flows[project.name]
    return runtime.store.change_durably(lambda change: create_request(change, project, flow, new, limit))


def create_request(
    change: Change, project: Project, flow: Flow, new: NewRequest, queued_limit: int
) -> tuple[str, bool]:
    """Store a request; return its id and whether it is new. Repeating an id returns the one that exists.

    Raises:
        RefusalError: The queue is full, or a dependency does not exist.
    """
    connection = change.connection
    if new.request_id:
        found = connection.execute(
            "SELECT project FROM subjects WHERE id = ?", (f"{REQUEST}/{new.request_id}",)
        ).fetchone()
        if found and found["project"] != project.name:
            raise RefusalError(
                409, "id_in_use", f"{new.request_id} belongs to another project", "Use another id"
            )
        if found:
            return new.request_id, False
    initial = flow.subjects[REQUEST].initial
    query = "SELECT count(*) FROM subjects WHERE kind = ? AND stage = ? AND ended = 0"
    if connection.execute(query, (REQUEST, initial)).fetchone()[0] >= queued_limit:
        raise RefusalError(
            429, "queue_full", f"{queued_limit} requests are already waiting", "Send it again later"
        )
    dependencies = [f"{REQUEST}/{name}" for name in new.depends_on]
    missing = sorted(set(dependencies) - set(select_subjects(connection, dependencies)))
    if missing:
        raise invalid(f"it depends on {', '.join(missing)}, which do not exist")
    name = new.request_id or _next_id(connection)
    request = Request(
        id=name,
        stage=initial,
        branch=Branch(name=f"astronous/{name}"),
        title=new.title,
        since=change.now,
        depends_on=tuple(dependencies),
        risk=new.risk,
        areas=new.areas,
        repository=project.repository,
        base_ref=project.base,
    )
    plan = {"text": new.text, "done_when": new.done_when}
    record = {"request": to_record(request), "plan": plan, NUMBER: _next_number(connection, project.name)}
    profile = f"{project.name}/{choose_profile(project, new.areas)}"
    connection.execute(
        "INSERT INTO subjects (id, kind, project, profile, stage, priority, since, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            f"{REQUEST}/{name}",
            REQUEST,
            project.name,
            profile,
            initial,
            new.priority,
            change.now,
            dump(record),
        ),
    )
    change.due.add(f"{REQUEST}/{name}")
    return name, True


def choose_profile(project: Project, areas: tuple[str, ...]) -> str:
    """Return the first profile that covers every area, or the default one."""
    for name, patterns in sorted(project.profiles.items()):
        if areas and all(any(fnmatch.fnmatchcase(area, pattern) for pattern in patterns) for area in areas):
            return name
    return DEFAULT_PROFILE


def cancel_request(change: Change, request: str, version: int, reason: str) -> str:
    """Record that a person gave up on a request; return its stage. The flow moves it when its work has stopped.

    Raises:
        RefusalError: It does not exist, has ended, or changed since the person looked at it.
    """
    key = f"{REQUEST}/{request}"
    row = change.connection.execute(
        "SELECT stage, version, ended, batch FROM subjects WHERE id = ?", (key,)
    ).fetchone()
    if not row:
        raise not_found(f"request {request}")
    if row["ended"]:
        raise RefusalError(409, "ended", f"{request} already ended in {row['stage']}")
    if row["version"] != version:
        raise RefusalError(409, "stale", f"{request} changed since version {version}", "Read it again")
    if not reason:
        raise invalid("a cancellation needs a `reason`")
    store_fact(
        change.connection, f"{key}/cancel.requested", Fact(True, observed_at=change.now, reason=reason)
    )
    change.due.add(key)
    return str(row["stage"])


def _names(data: Mapping[str, Any], name: str) -> tuple[str, ...]:
    found = data.get(name, [])
    if not isinstance(found, list) or not all(isinstance(item, str) and item.strip() for item in found):
        raise invalid(f"`{name}` must be a list of texts")
    return tuple(item.strip() for item in found)


def _next_number(connection: sqlite3.Connection, project: str) -> int:
    """Return the short number by which people name a request. It is never given twice in a project."""
    key = f"number/{project}"
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    number = int(row["value"]) + 1 if row else 1
    connection.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(number)))
    return number


def _next_id(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT value FROM meta WHERE key = 'requests'").fetchone()
    number = int(row["value"]) if row else 0
    while True:
        number += 1
        if not connection.execute(
            "SELECT 1 FROM subjects WHERE id = ?", (f"{REQUEST}/r-{number}",)
        ).fetchone():
            break
    connection.execute("INSERT OR REPLACE INTO meta VALUES ('requests', ?)", (str(number),))
    return f"r-{number}"

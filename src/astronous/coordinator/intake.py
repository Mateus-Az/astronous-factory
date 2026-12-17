"""Creates, edits, holds, releases and cancels requests. Checks what was asked, never whether it is a good idea."""

import fnmatch
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.config.model import Project
from astronous.coordinator.errors import RefusalError, invalid, not_found
from astronous.coordinator.rows import NUMBER, REQUEST, SubjectRow, dump, select_subjects, store_fact
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.store import Change
from astronous.engine.facts import Fact
from astronous.engine.flow import Flow
from astronous.engine.state.model import Branch, Request, to_record

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
DEFAULT_PROFILE = "default"
MAX_PRIORITY = 1000
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS = 20
_NAME_BYTES = 200
EDIT = "edit"
PARKED = "backlog"
HOLD = "hold.requested"
"""Rule and action under which a change by a person is journaled. The engine did not decide it."""
_EDITABLE = ("text", "done_when", "areas", "depends_on", "risk")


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
    hold: bool = False
    attachments: tuple[tuple[str, str], ...] = ()
    """Name and SHA-256 of each file, whose content the coordinator already has."""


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
    hold = data.get("hold", False)
    if not isinstance(hold, bool):
        raise invalid("`hold` must be true or false")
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
        hold=hold,
        attachments=_attachments(data.get("attachments", [])),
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
        parts = [name for name, item in active.configuration.projects.items() if item.group == new.project]
        if parts:
            raise invalid(f"project {new.project} has several repositories; name one: {', '.join(parts)}")
        raise not_found(f"project {new.project}")
    _require_known_risk(new.risk, active.policy.risk_levels)
    for name, sha256 in new.attachments:
        require_attachment_size(name, runtime.attachments.find(sha256).stat().st_size)
    limit = active.configuration.factory.queued_requests
    flow = active.flows[project.name]
    return runtime.store.change_durably(lambda change: create_request(change, project, flow, new, limit))


def submit_by_person(runtime: Runtime, data: Mapping[str, Any]) -> tuple[str, bool]:
    """Submit for a person, who can name areas; issues and signals cannot, so they are never refused for it.

    Raises:
        RefusalError: As `submit`, or the project requires areas and none is given.
    """
    new = parse_request(data)
    project = runtime.active.configuration.projects.get(new.project)
    if project:
        _require_areas(project, new.areas)
    return submit(runtime, data)


def _require_areas(project: Project, areas: tuple[str, ...]) -> None:
    if project.areas == "required" and not areas:
        raise invalid(f"project {project.name} requires areas; name the files it may change with `--area`")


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
    plan: dict[str, Any] = {"text": new.text, "done_when": new.done_when}
    if new.attachments:
        plan["attachments"] = [{"name": file, "sha256": sha256} for file, sha256 in new.attachments]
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
    if new.hold:
        store_fact(
            connection,
            f"{REQUEST}/{name}/{HOLD}",
            Fact(True, observed_at=change.now, reason="held when it was submitted"),
        )
    change.due.add(f"{REQUEST}/{name}")
    return name, True


def edit(runtime: Runtime, request: str, data: Mapping[str, Any]) -> str:
    """Change what a request asks for while none of its work has started; return its stage.

    Args:
        data: `version` as the request showed it, `by`, and the new value of each field to change.

    Raises:
        RefusalError: A field is wrong, work already started, or it changed since the person looked at it.
    """
    changes = {name: data[name] for name in _EDITABLE if name in data}
    unknown = sorted(set(data) - set(_EDITABLE) - {"version", "by"})
    if unknown:
        raise invalid(f"unknown field {', '.join(unknown)}")
    if not changes:
        raise invalid(f"nothing to change; give one of {', '.join(_EDITABLE)}")
    version, by = data.get("version"), data.get("by")
    if isinstance(version, bool) or not isinstance(version, int):
        raise invalid("`version` must be the number that the request showed")
    if not isinstance(by, str) or not by.strip():
        raise invalid("`by` must say who edits")
    active = runtime.active

    def store(change: Change) -> str:
        row = _find_editable(change.connection, request, version, active.flows)
        new = parse_request({**_asked(row), **changes})
        if "risk" in changes:
            _require_known_risk(new.risk, active.policy.risk_levels)
        if "areas" in changes:
            _require_areas(active.configuration.projects[row.project], new.areas)
        _replace(change, row, new, active.configuration.projects[row.project])
        _journal(change, row, by.strip(), new, sorted(changes))
        return row.stage

    return runtime.store.change_durably(store)


def _find_editable(
    connection: sqlite3.Connection, request: str, version: int, flows: Mapping[str, Flow]
) -> SubjectRow:
    key = f"{REQUEST}/{request}"
    found = connection.execute("SELECT * FROM subjects WHERE id = ?", (key,)).fetchone()
    if not found:
        raise not_found(f"request {request}")
    if found["ended"]:
        raise RefusalError(409, "ended", f"{request} already ended in {found['stage']}")
    row = SubjectRow.read(found)
    # A job with a specification was ordered with the old fields; dependencies only count in the first stage.
    ordered = connection.execute("SELECT 1 FROM jobs WHERE subject = ? AND spec <> ''", (key,)).fetchone()
    editable = (flows[row.project].subjects[REQUEST].initial, PARKED)
    if ordered or row.stage not in editable:
        raise RefusalError(
            409,
            "started",
            f"work on {request} already started (it is in {row.stage}), so it cannot be edited",
            "Cancel it and submit a new one",
        )
    if row.version != version:
        raise RefusalError(409, "stale", f"{request} changed since version {version}", "Read it again")
    return row


def _asked(row: SubjectRow) -> dict[str, Any]:
    """Return a stored request in the form of a new one, so that an edit passes the same checks."""
    return {
        "project": row.project,
        "title": row.state["title"],
        "text": row.plan["text"],
        "done_when": row.plan["done_when"],
        "areas": list(row.state["areas"]),
        "depends_on": list(row.state["depends_on"]),
        "risk": row.state["risk"],
    }


def _replace(change: Change, row: SubjectRow, new: NewRequest, project: Project) -> None:
    dependencies = [f"{REQUEST}/{name}" for name in new.depends_on]
    _require_dependencies(change.connection, row.id, dependencies)
    state = {**row.state, "areas": list(new.areas), "depends_on": dependencies, "risk": new.risk}
    plan = {**row.plan, "text": new.text, "done_when": new.done_when}
    record = dump({**row.record, "request": state, "plan": plan})
    profile = f"{project.name}/{choose_profile(project, new.areas)}"
    # The new version makes a cycle that read the old fields drop what it decided.
    change.connection.execute(
        "UPDATE subjects SET version = version + 1, profile = ?, record = ? WHERE id = ?",
        (profile, record, row.id),
    )
    change.due.add(row.id)


def _require_dependencies(connection: sqlite3.Connection, subject: str, dependencies: list[str]) -> None:
    """Refuse dependencies that do not exist, or that wait for the request itself and so would never end."""
    found = select_subjects(connection, dependencies)
    if missing := sorted(set(dependencies) - set(found)):
        raise invalid(f"it depends on {', '.join(missing)}, which do not exist")
    seen: set[str] = set()
    while found:
        if subject in found:
            raise invalid("it cannot depend on itself or on a request that waits for it")
        seen |= found.keys()
        after = {name for row in found.values() for name in row.state["depends_on"]}
        found = select_subjects(connection, sorted(after - seen))


def _journal(change: Change, row: SubjectRow, by: str, new: NewRequest, changed: list[str]) -> None:
    """Record the edit among the decisions, where `why` and the events read it."""
    query = "INSERT INTO journal (at, mode) VALUES (?, ?)"
    number = change.connection.execute(query, (change.now, EDIT)).lastrowid
    facts = [f"{name} = {getattr(new, name)!r}" for name in changed]
    change.connection.execute(
        "INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?)",
        (row.id, number, f"{row.id}/{EDIT}", EDIT, f"{by} changed {', '.join(changed)}", "done", dump(facts)),
    )


def _require_known_risk(risk: str, levels: Sequence[str]) -> None:
    if risk and risk not in levels:
        raise invalid(f"the risk {risk!r} is not known", f"Use one of {', '.join(levels)}")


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


def hold_request(change: Change, flows: Mapping[str, Flow], request: str, data: Mapping[str, Any]) -> str:
    """Park a request whose work has not started, so that it never starts until released; return its stage.

    Args:
        data: `version` as the request showed it, `by` and the `reason` for the hold.

    Raises:
        RefusalError: It does not exist, has ended, changed since the person looked at it, has no reason,
            or its work already started.
    """
    version, by, reason = _read_version(data), _read_by(data), data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise invalid("a hold needs a `reason`")
    key = f"{REQUEST}/{request}"
    row = _read_open(change, request, version)
    project = change.connection.execute("SELECT project FROM subjects WHERE id = ?", (key,)).fetchone()[0]
    if row["stage"] not in (flows[project].subjects[REQUEST].initial, PARKED):
        raise RefusalError(
            409,
            "started",
            f"work on {request} already started (it is in {row['stage']}), so it cannot be held",
            "Cancel it, or wait for it to stop",
        )
    held = Fact(True, observed_at=change.now, reason=f"held by {by}: {reason.strip()}")
    store_fact(change.connection, f"{key}/{HOLD}", held)
    change.due.add(key)
    return str(row["stage"])


def _read_version(data: Mapping[str, Any]) -> int:
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise invalid("`version` must be the number that the request showed")
    return version


def _read_by(data: Mapping[str, Any]) -> str:
    by = data.get("by")
    if not isinstance(by, str) or not by.strip():
        raise invalid("`by` must say who decides")
    return by.strip()


def _read_open(change: Change, request: str, version: int) -> sqlite3.Row:
    row = change.connection.execute(
        "SELECT stage, version, ended FROM subjects WHERE id = ?", (f"{REQUEST}/{request}",)
    ).fetchone()
    if not row:
        raise not_found(f"request {request}")
    if row["ended"]:
        raise RefusalError(409, "ended", f"{request} already ended in {row['stage']}")
    if row["version"] != version:
        raise RefusalError(409, "stale", f"{request} changed since version {version}", "Read it again")
    return row  # type: ignore[no-any-return]


def release_request(change: Change, request: str, data: Mapping[str, Any]) -> str:
    """Let a held request go on; return its stage. The flow moves it back to the queue.

    Args:
        data: `version` as the request showed it, and `by`.

    Raises:
        RefusalError: It does not exist, has ended, changed since the person looked at it, or is not held.
    """
    version, by = _read_version(data), _read_by(data)
    key = f"{REQUEST}/{request}"
    row = _read_open(change, request, version)
    held = change.connection.execute("SELECT value FROM facts WHERE key = ?", (f"{key}/{HOLD}",)).fetchone()
    if not held or held["value"] != dump(True):
        raise RefusalError(409, "not_held", f"{request} is not held", "Hold it first, or leave it as it is")
    store_fact(
        change.connection, f"{key}/{HOLD}", Fact(False, observed_at=change.now, reason=f"released by {by}")
    )
    change.due.add(key)
    return str(row["stage"])


def require_attachment_size(name: str, size: int) -> None:
    """Refuse an attachment over the limit.

    Raises:
        RefusalError: It has more than `MAX_ATTACHMENT_BYTES` bytes.
    """
    if size > MAX_ATTACHMENT_BYTES:
        message = f"{name} has {size} bytes; an attachment may have up to {MAX_ATTACHMENT_BYTES} bytes"
        raise RefusalError(413, "too_large", message)


def _attachments(found: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(found, list) or len(found) > MAX_ATTACHMENTS:
        raise invalid(f"`attachments` must be a list of up to {MAX_ATTACHMENTS} files")
    files = []
    for item in found:
        name, sha256 = (item.get("name"), item.get("sha256")) if isinstance(item, Mapping) else (None, None)
        if not (isinstance(name, str) and _is_file_name(name) and isinstance(sha256, str)):
            raise invalid("each attachment needs a `name` that is a plain file name, and its `sha256`")
        files.append((name, sha256))
    if len({name for name, _ in files}) != len(files):
        raise invalid("two attachments have the same name", "Rename one of them")
    return tuple(files)


def _is_file_name(name: str) -> bool:
    if name in ("", ".", "..") or "/" in name or not name.isprintable():
        return False
    return len(name.encode()) <= _NAME_BYTES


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

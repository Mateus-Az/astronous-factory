"""The routes of people: requests, questions, accounts, machines, configuration and status."""

import time
from collections.abc import Callable
from typing import Any

from astronous.config import Busy, difference, load
from astronous.coordinator import board, intake, queries
from astronous.coordinator.activation import activate_flow, read_active_flows
from astronous.coordinator.active import activate
from astronous.coordinator.api import Call, Reply, Role, Route, read_number, read_text
from astronous.coordinator.capacity import all_limits
from astronous.coordinator.errors import RefusalError, invalid, not_found
from astronous.coordinator.held_groups import release_groups
from astronous.coordinator.jobs import UNTIL_A_PERSON
from astronous.coordinator.nearness import leave_note
from astronous.coordinator.people import Answer, answer
from astronous.coordinator.preview import read_preview
from astronous.coordinator.project_queue import order_queue, set_pause
from astronous.coordinator.replay import replay
from astronous.coordinator.reports import read_report
from astronous.coordinator.rows import REQUEST
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.snapshot import read_fleet
from astronous.coordinator.splitting import open_accepted
from astronous.coordinator.store import Change

LONGEST_WAIT_S = 20.0
_LOOK_EVERY_S = 0.5


class OperatorRoutes:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    def routes(self) -> list[Route]:
        found: list[tuple[str, str, Callable[..., Reply]]] = [
            ("POST", "/v1/requests", self.create_request),
            ("GET", "/v1/requests", self.list_requests),
            ("GET", "/v1/requests/{request}", self.show_request),
            ("GET", "/v1/requests/{request}/explain", self.explain),
            ("GET", "/v1/requests/{request}/replay", self.replay),
            ("GET", "/v1/requests/{request}/prompt", self.preview_prompt),
            ("POST", "/v1/requests/{request}/cancel", self.cancel_request),
            ("POST", "/v1/requests/{request}/hold", self.hold_request),
            ("POST", "/v1/requests/{request}/release", self.release_request),
            ("POST", "/v1/requests/{request}/edit", self.edit_request),
            ("POST", "/v1/requests/{request}/note", self.note_request),
            ("GET", "/v1/questions", self.list_questions),
            ("POST", "/v1/questions/{question}/answer", self.answer),
            ("POST", "/v1/accounts/{account}/pause", self.pause_account),
            ("POST", "/v1/accounts/{account}/resume", self.resume_account),
            ("POST", "/v1/machines/{machine}/drain", self.drain_machine),
            ("POST", "/v1/machines/{machine}/resume", self.resume_machine),
            ("POST", "/v1/projects/{project}/pause", self.pause_project),
            ("POST", "/v1/projects/{project}/resume", self.resume_project),
            ("POST", "/v1/projects/{project}/order", self.order_project),
            ("POST", "/v1/config/reload", self.reload),
            ("POST", "/v1/flows/{flow_hash}/activate", self.activate_flow),
            ("GET", "/v1/evidence/{sha256}", self.show_evidence),
            ("GET", "/v1/status", self.show_status),
            ("GET", "/v1/board", self.show_board),
            ("GET", "/v1/reports/{name}", self.show_report),
            ("GET", "/v1/events", self.list_events),
        ]
        upload = Route(
            "PUT", "/v1/attachments/{sha256}", Role.OPERATOR, self.store_attachment, is_upload=True
        )
        return [upload, *(Route(method, path, Role.OPERATOR, operation) for method, path, operation in found)]

    def create_request(self, call: Call) -> Reply:
        name, is_new = intake.submit_by_person(self._runtime, call.body)
        shown = self._read(queries.show_request, name)
        return Reply(201 if is_new else 200, {"id": name, "stage": shown["stage"]})

    def store_attachment(self, call: Call, sha256: str) -> Reply:
        assert call.stream is not None
        intake.require_attachment_size("the file", call.size)
        self._runtime.attachments.save(sha256, call.stream, call.size)
        return Reply(200, {"sha256": sha256})

    def list_requests(self, call: Call) -> Reply:
        project, stage, after = (call.query.get(name, "") for name in ("project", "stage", "after"))
        return Reply(200, self._read(queries.list_requests, project, stage, after))

    def show_request(self, call: Call, request: str) -> Reply:
        return Reply(200, self._read(queries.show_request, request))

    def explain(self, call: Call, request: str) -> Reply:
        return Reply(200, self._read(queries.explain, request))

    def replay(self, call: Call, request: str) -> Reply:
        return Reply(200, self._read(replay, request))

    def preview_prompt(self, call: Call, request: str) -> Reply:
        """Return what a worker needs to write the prompt of a role, without ordering the job."""
        runtime = self._runtime
        role, provider = read_text(call.query, "role"), call.query.get("provider", "")
        found = self._read(
            read_preview,
            runtime.active,
            runtime.memory,
            runtime.store.clock(),
            request,
            role,
            provider,
        )
        return Reply(200, {**found, "settings": runtime.machine_settings(found["machine"])})

    def cancel_request(self, call: Call, request: str) -> Reply:
        version, reason = call.body.get("version"), read_text(call.body, "reason")
        if isinstance(version, bool) or not isinstance(version, int):
            raise invalid("`version` must be the number that the request showed")
        stage = self._runtime.store.change_durably(
            lambda change: intake.cancel_request(change, request, version, reason)
        )
        return Reply(200, {"stage": stage})

    def hold_request(self, call: Call, request: str) -> Reply:
        flows = self._runtime.active.flows
        stage = self._runtime.store.change_durably(
            lambda change: intake.hold_request(change, flows, request, call.body)
        )
        return Reply(200, {"stage": stage})

    def release_request(self, call: Call, request: str) -> Reply:
        stage = self._runtime.store.change_durably(
            lambda change: intake.release_request(change, request, call.body)
        )
        return Reply(200, {"stage": stage})

    def edit_request(self, call: Call, request: str) -> Reply:
        return Reply(200, {"stage": intake.edit(self._runtime, request, call.body)})

    def note_request(self, call: Call, request: str) -> Reply:
        text, by = read_text(call.body, "text"), read_text(call.body, "by")
        stage = self._runtime.store.change_durably(lambda change: leave_note(change, request, text, by))
        return Reply(200, {"stage": stage})

    def list_questions(self, call: Call) -> Reply:
        return Reply(200, self._read(queries.list_questions))

    def show_evidence(self, call: Call, sha256: str) -> Reply:
        return Reply(200, file=self._runtime.blobs.find(sha256))

    def answer(self, call: Call, question: str) -> Reply:
        members = call.body.get("members") or []
        if not isinstance(members, list) or not all(isinstance(item, str) for item in members):
            raise invalid("`members` must be a list of requests")
        given = Answer(
            question=question,
            answer=read_text(call.body, "answer"),
            by=read_text(call.body, "by"),
            basis=str(call.body.get("basis") or ""),
            note=str(call.body.get("note") or ""),
            members=tuple(f"request/{item.removeprefix('request/')}" for item in members),
        )
        active = self._runtime.active

        def record(change: Change) -> None:
            answer(change, active.flows, given)
            open_accepted(change, active, question)

        self._runtime.store.change_durably(record)
        return Reply(200, {"id": question, "answer": given.answer})

    def pause_account(self, call: Call, account: str) -> Reply:
        return self._set_account(call, account, UNTIL_A_PERSON, "paused")

    def resume_account(self, call: Call, account: str) -> Reply:
        return self._set_account(call, account, 0.0, "active")

    def drain_machine(self, call: Call, machine: str) -> Reply:
        return self._set_machine(call, machine, "draining")

    def resume_machine(self, call: Call, machine: str) -> Reply:
        return self._set_machine(call, machine, "active")

    def pause_project(self, call: Call, project: str) -> Reply:
        by, reason = read_text(call.body, "by"), str(call.body.get("reason") or "")
        names = self._find_projects(project)

        def store(change: Change) -> None:
            for name in names:
                set_pause(change, name, f"{by}: {reason}")

        self._runtime.store.change(store)
        return Reply(200, {"id": project, "state": "paused"})

    def resume_project(self, call: Call, project: str) -> Reply:
        """End a pause, and try the groups again whose base failed, for example because of a machine."""
        read_text(call.body, "by")
        names = self._find_projects(project)

        def store(change: Change) -> int:
            for name in names:
                set_pause(change, name, "")
            return sum(release_groups(change, name) for name in names)

        return Reply(200, {"id": project, "released": self._runtime.store.change(store)})

    def order_project(self, call: Call, project: str) -> Reply:
        """Make the waiting requests start in the order of the list."""
        read_text(call.body, "by")
        self._require_project(project)
        names = call.body.get("requests")
        if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
            raise invalid("`requests` must be a list of requests")
        initial = self._runtime.active.flows[project].subjects[REQUEST].initial
        changed = self._runtime.store.change(lambda change: order_queue(change, project, initial, names))
        return Reply(200, {"id": project, "changed": changed})

    def _find_projects(self, project: str) -> list[str]:
        """Return the project itself, or every repository of one that has several."""
        projects = self._runtime.active.configuration.projects
        names = [name for name, found in projects.items() if project in (name, found.group)]
        if not names:
            raise not_found(f"project {project}")
        return names

    def _require_project(self, project: str) -> None:
        if project not in self._runtime.active.configuration.projects:
            raise not_found(f"project {project}")

    def reload(self, call: Call) -> Reply:
        """Read the file again and use it, or say everything that is wrong with it and change nothing."""
        read_text(call.body, "by")
        runtime = self._runtime
        with runtime.swap:
            loaded = load(runtime.active.configuration.path)
            change = difference(runtime.active.configuration, loaded.configuration, self._read(_read_busy))
            if change.refusals:
                raise RefusalError(409, "busy", "; ".join(change.refusals))
            flows = runtime.store.change(lambda item: read_active_flows(item, loaded.configuration))
            runtime.use(activate(loaded.configuration, flows, runtime.home))
        warnings = [*loaded.warnings, *(f"{path}: needs a restart" for path in change.restart)]
        return Reply(200, {"changes": list(change.changes), "warnings": warnings})

    def activate_flow(self, call: Call, flow_hash: str) -> Reply:
        read_text(call.body, "by")
        runtime = self._runtime
        with runtime.swap:
            configuration = runtime.active.configuration
            projects = runtime.store.change_durably(
                lambda change: activate_flow(change, configuration, flow_hash)
            )
            flows = runtime.store.change(lambda change: read_active_flows(change, configuration))
            runtime.use(activate(configuration, flows, runtime.home))
        return Reply(
            200, {"changes": [f"{name}: runs the flow {flow_hash[:12]}" for name in projects], "warnings": []}
        )

    def show_status(self, call: Call) -> Reply:
        runtime = self._runtime
        with runtime.store.database.read() as connection:
            fleet = read_fleet(connection, runtime.active.configuration, runtime.store.clock())
            used = runtime.memory.pools.used()
            return Reply(200, queries.show_status(connection, fleet, all_limits(fleet), used))

    def show_board(self, call: Call) -> Reply:
        active = self._runtime.active
        return Reply(
            200, self._read(board.show_board, active.configuration, active.flows, self._runtime.store.clock())
        )

    def show_report(self, call: Call, name: str) -> Reply:
        return Reply(200, self._read(read_report, self._runtime.home, self._runtime.active, name))

    def list_events(self, call: Call) -> Reply:
        """Return the decisions after `after`, waiting for the first one if there is none yet."""
        after = int(read_number(call.query, "after", 2**62))
        deadline = time.monotonic() + read_number(call.query, "wait_s", LONGEST_WAIT_S)
        while True:
            found = self._read(queries.list_events, after)
            if found["items"] or time.monotonic() >= deadline or self._runtime.stopping.wait(_LOOK_EVERY_S):
                return Reply(200, found)

    def _set_account(self, call: Call, account: str, until: float, state: str) -> Reply:
        by, reason = read_text(call.body, "by"), str(call.body.get("reason") or "")
        if account not in self._runtime.active.configuration.accounts:
            raise not_found(f"account {account}")

        def store(change: Change) -> None:
            change.connection.execute(
                "INSERT INTO accounts (id, paused_until, reason) VALUES (?, ?, ?) ON CONFLICT (id) DO UPDATE "
                "SET paused_until = excluded.paused_until, reason = excluded.reason",
                (account, until, f"{by}: {reason}" if until else ""),
            )
            change.facts.add(f"limit/account:{account}")

        self._runtime.store.change(store)
        return Reply(200, {"id": account, "state": state})

    def _set_machine(self, call: Call, machine: str, state: str) -> Reply:
        read_text(call.body, "by")
        if machine not in self._runtime.active.configuration.machines:
            raise not_found(f"machine {machine}")

        def store(change: Change) -> None:
            change.connection.execute("INSERT OR IGNORE INTO machines (id) VALUES (?)", (machine,))
            change.connection.execute("UPDATE machines SET state = ? WHERE id = ?", (state, machine))
            change.facts.add(f"limit/machine:{machine}")

        self._runtime.store.change(store)
        return Reply(200, {"id": machine, "state": state})

    def _read(self, query: Callable[..., Any], *arguments: Any) -> Any:
        with self._runtime.store.database.read() as connection:
            return query(connection, *arguments)


def _read_busy(connection: Any) -> Busy:
    """Return the names that open work still needs."""
    rows = connection.execute(
        "SELECT project, machine, account FROM jobs WHERE status IN ('queued', 'leased')"
    ).fetchall()
    projects = connection.execute("SELECT DISTINCT project FROM subjects WHERE ended = 0")
    return Busy(
        projects=frozenset(row["project"] for row in projects),
        machines=frozenset(row["machine"] for row in rows),
        accounts=frozenset(row["account"] for row in rows),
    )

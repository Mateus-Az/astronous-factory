"""The routes of the workers: join, claim, sync, and evidence both ways. Reads the input, calls one change, shapes the answer."""

import time
from typing import Any

from astronous.coordinator import jobs, leases
from astronous.coordinator.api import Call, Reply, Role, Route, read_number, read_text
from astronous.coordinator.errors import RefusalError, invalid
from astronous.coordinator.rows import BATCH, REQUEST, dump
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.sync import apply_heartbeat, parse_amounts, parse_heartbeat, parse_holds

LONGEST_WAIT_S = 20.0
_UNPROVED_MERGES = (
    "SELECT DISTINCT subjects.project FROM json_each(?) AS projects "
    "JOIN subjects ON subjects.project = projects.value AND subjects.kind = ? AND subjects.ended = 0 "
    "JOIN jobs ON jobs.subject = subjects.id "
    "WHERE jobs.machine = ? AND jobs.kind = 'merge' AND jobs.status = 'finished'"
)


class WorkerRoutes:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime

    def routes(self) -> list[Route]:
        return [
            Route("POST", "/v1/machines/{machine}/join", Role.WORKER, self.join),
            Route("POST", "/v1/machines/{machine}/claim", Role.WORKER, self.claim),
            Route("POST", "/v1/machines/{machine}/sync", Role.WORKER, self.sync),
            Route("PUT", "/v1/evidence/{sha256}", Role.WORKER, self.store_evidence, is_upload=True),
            Route("GET", "/v1/attachments/{sha256}", Role.WORKER, self.show_attachment),
            # A reviewer of pictures reads those that another machine took of its request.
            Route("GET", "/v1/evidence/{sha256}", Role.WORKER, self.show_evidence),
        ]

    def show_attachment(self, call: Call, sha256: str) -> Reply:
        return Reply(200, file=self._runtime.attachments.find(sha256))

    def join(self, call: Call, machine: str) -> Reply:
        self._require_machine(machine)
        runtime, terms = self._runtime, self._runtime.terms
        request = {
            "boot_id": read_text(call.body, "boot_id"),
            "measured": parse_amounts(call.body.get("measured")),
            "holds": parse_holds(call.body.get("holds")),
            "holding": _read_holding(call.body.get("holding")),
        }
        joined = runtime.store.change(
            lambda change: leases.join(change, terms, machine, request, runtime.make_token)
        )
        runtime.settle(machine)
        return Reply(
            200,
            {
                "worker_session": joined.worker_session,
                "coordinator_boot": runtime.boot,
                "lease_s": terms.lease,
                "heartbeat_s": terms.heartbeat,
                "keep": list(joined.keep),
                "stop": list(joined.stop),
                "settings": runtime.machine_settings(machine),
                "settings_hash": runtime.settings_hash(machine),
            },
        )

    def claim(self, call: Call, machine: str) -> Reply:
        """Lease work, waiting for some to appear. Nothing is written while there is none."""
        self._require_machine(machine)
        worker_session = read_text(call.body, "worker_session")
        free = parse_amounts(call.body.get("free"))
        deadline = time.monotonic() + read_number(call.body, "wait_s", LONGEST_WAIT_S)
        bells = self._runtime.bells
        bell, freed = bells.of(machine), bells.freed[machine]
        while True:
            # Cleared before looking, so that work which arrives in between rings it again.
            bell.clear()
            is_ready = self._has_work(machine, worker_session)
            grants = self._grant(machine, worker_session, free) if is_ready else []
            remaining = deadline - time.monotonic()
            # Work that only fits since a job ended: the worker has to ask again and say what is free now.
            is_outdated = is_ready and freed != bells.freed[machine]
            if grants or is_outdated or remaining <= 0 or self._runtime.stopping.is_set():
                return Reply(200, {"jobs": [vars(grant) for grant in grants]})
            bell.wait(remaining)

    def sync(self, call: Call, machine: str) -> Reply:
        self._require_machine(machine)
        runtime, terms = self._runtime, self._runtime.terms
        configuration, flows = runtime.active.configuration, runtime.active.flows
        heartbeat = parse_heartbeat(call.body, runtime.blobs.has)
        answer = runtime.store.change(
            lambda change: apply_heartbeat(change, terms, flows, configuration.machines[machine], heartbeat)
        )
        if heartbeat.results:
            runtime.bells.freed[machine] += 1
            runtime.bells.ring([machine])
        return Reply(
            200,
            {
                "lease_s": terms.lease,
                **vars(answer),
                "watch": self._watch(machine),
                "settings_hash": runtime.settings_hash(machine),
            },
        )

    def store_evidence(self, call: Call, sha256: str) -> Reply:
        if call.stream is None:
            raise invalid("evidence needs a body")
        is_new = self._runtime.blobs.save(sha256, call.stream, call.size)
        return Reply(201 if is_new else 200, {"sha256": sha256})

    def show_evidence(self, call: Call, sha256: str) -> Reply:
        return Reply(200, file=self._runtime.blobs.find(sha256))

    def _require_machine(self, machine: str) -> None:
        if machine not in self._runtime.active.configuration.machines:
            raise RefusalError(
                404,
                "unknown_machine",
                f"{machine} is not in the configuration",
                "Add it to `machines` and reload",
            )

    def _has_work(self, machine: str, worker_session: str) -> bool:
        with self._runtime.store.database.read() as connection:
            leases.require_session(connection, self._runtime.terms, machine, worker_session)
            if not self._runtime.is_granting():
                return False
            query = "SELECT 1 FROM jobs WHERE machine = ? AND status = 'queued' AND not_before <= ? LIMIT 1"
            now = self._runtime.store.clock()
            return connection.execute(query, (machine, now)).fetchone() is not None

    def _grant(self, machine: str, worker_session: str, free: dict[str, float]) -> list[jobs.Grant]:
        runtime, terms = self._runtime, self._runtime.terms

        def grant(change: Any) -> list[jobs.Grant]:
            leases.require_session(change.connection, terms, machine, worker_session)
            return jobs.claim(change, machine, free, runtime.make_token)

        return runtime.store.change(grant)

    def _watch(self, machine: str) -> list[dict[str, Any]]:
        """Return what this machine must look up in Git: the projects whose turn it has among the live machines."""
        active, now = self._runtime.active, self._runtime.store.clock()
        with self._runtime.store.database.read() as connection:
            live = [
                row["id"]
                for row in connection.execute(
                    "SELECT id FROM machines WHERE lease_until > ? ORDER BY id", (now,)
                )
            ]
            if machine not in live:
                return []
            projects = sorted(active.configuration.projects)
            # Whoever just moved a target branch looks too, so that the merge is proved now and not at the next round.
            merged = {
                row["project"]
                for row in connection.execute(_UNPROVED_MERGES, (dump(projects), BATCH, machine))
            }
            mine = [
                name
                for place, name in enumerate(projects)
                if live[place % len(live)] == machine or name in merged
            ]
            watched = []
            for name in mine:
                project = active.configuration.projects[name]
                base = connection.execute(
                    "SELECT value FROM facts WHERE key = ?", (f"project/{name}/base.commit",)
                ).fetchone()
                query = (
                    "SELECT id, commit_id FROM subjects WHERE project = ? AND kind IN (?, ?) AND ended = 0 "
                    "AND commit_id <> '' ORDER BY id"
                )
                commits = connection.execute(query, (name, REQUEST, BATCH))
                watched.append(
                    {
                        "project": name,
                        "repository": project.repository,
                        "base": project.base,
                        "base_commit": base["value"].strip('"') if base else "",
                        "commits": [{"subject": row["id"], "commit": row["commit_id"]} for row in commits],
                        "collision": active.configuration.rules.get("collision"),
                    }
                )
        return watched


def _read_holding(value: Any) -> list[dict[str, str]]:
    items = value or []
    if not isinstance(items, list) or not all(
        isinstance(item, dict) and isinstance(item.get("key"), str) and isinstance(item.get("token"), str)
        for item in items
    ):
        raise invalid("`holding` must be a list of `key` and `token`")
    return items

"""A small factory for the coordinator's tests: configuration as values, time as data, and a scripted worker."""

import itertools
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.files import read_yaml
from astronous.config.model import (
    Account,
    Adapter,
    Configuration,
    Factory,
    Gate,
    Machine,
    Project,
    Provider,
    Step,
)
from astronous.coordinator.api import Api, Call, Reply, Role
from astronous.coordinator.cycle import Cycles
from astronous.coordinator.operator_routes import OperatorRoutes
from astronous.coordinator.rows import store_fact
from astronous.coordinator.runtime import Runtime
from astronous.coordinator.worker_routes import WorkerRoutes
from astronous.engine.facts import Fact
from astronous.engine.flow import DEFAULT_FLOW
from astronous.engine.flow_parser import parse_flow
from astronous.engine.state.settings import DEFAULTS

FLOW = parse_flow(DEFAULT_FLOW.read_text(encoding="utf-8"))
LEASE, HEARTBEAT, GRACE = 300.0, 10.0, FLOW.limits.lease_grace
BASE = "b" * 40


def commit(number: int) -> str:
    return f"{number:040x}"


def complete_stages() -> dict[str, Any]:
    """Return the packaged stages with the moves that the default flow needs."""
    stages: dict[str, Any] = read_yaml(DEFAULTS)["stages"]
    for name, stage in stages.items():
        if name not in ("main", "cancelled"):
            wanted = ["cancelled", "escalated"] if name != "escalated" else []
            stage["next"] = [*stage["next"], *(target for target in wanted if target not in stage["next"])]
    return stages


def make_configuration(folder: Path, **changes: Any) -> Configuration:
    for name in ("worker", "operator"):
        (folder / name).write_text(f"secret-of-the-{name}", encoding="utf-8")
    check = Gate("fast", (Step("check", ("check",)),), 600.0, {"cpu": 1})
    shots = Gate(
        "shots", (Step("capture", ("capture",)),), 600.0, {"cpu": 1}, ("wide", "narrow"), "{variant}.png"
    )
    gates = {"gate": "fast", "tests": "fast", "evidence": "shots"}
    configuration = Configuration(
        path=folder / "astronous.yaml",
        hash="1",
        factory=Factory("127.0.0.1", 0, folder / "worker", folder / "operator", LEASE, HEARTBEAT, 40, 1000),
        people={},
        adapters={"events": Adapter("events", {"start": ["agent-cli"]})},
        providers={"provider-a": Provider("provider-a", "events", ("model-large",), 30)},
        accounts={
            "account-a": Account(
                "account-a", "provider-a", "~/.agent-a", ("machine-a", "machine-b"), 30, True
            )
        },
        machines={name: Machine(name, {"agent": 20, "cpu": 16}) for name in ("machine-a", "machine-b")},
        flows={"standard": FLOW},
        gates={"fast": check, "shots": shots},
        projects={
            "web-shop": Project(
                "web-shop",
                "ssh://git.example/web-shop.git",
                "origin/main",
                "standard",
                gates,
                1,
                30,
                30,
                ("code",),
            )
        },
        rules={"state": {"stages": complete_stages()}},
    )
    return replace(configuration, **changes)


class World:
    """A coordinator without threads of its own for cycles and sockets, so that a test decides when each runs."""

    def __init__(self, folder: Path, configuration: Configuration, knows_base: bool = True) -> None:
        self.folder = folder
        self.configuration = configuration
        self.knows_base = knows_base
        self.now = 1_000_000.0
        self.tokens = (f"token-{number:06d}" for number in itertools.count())
        self.start()

    def start(self) -> None:
        self.runtime = Runtime(
            self.configuration, self.folder / "home", lambda: self.now, lambda: next(self.tokens)
        )
        self.cycles = Cycles(self.runtime.store, self.runtime.memory, lambda: self.runtime.active)
        for project in self.configuration.projects if self.knows_base else ():
            fact = Fact(BASE, observed_at=self.now)
            key = f"project/{project}/base.commit"
            self.runtime.store.change(
                lambda change, key=key, fact=fact: store_fact(change.connection, key, fact)
            )  # type: ignore[misc]
        self.api = Api([*WorkerRoutes(self.runtime).routes(), *OperatorRoutes(self.runtime).routes()])

    def stop(self) -> None:
        self.runtime.stop()
        self.runtime.store.close()

    def run(self, most: int = 50) -> None:
        """Run cycles until nothing is due."""
        for _ in range(most):
            if not self.cycles.run():
                return
        raise AssertionError("the cycles never came to rest")

    def reach_disk(self) -> None:
        """Wait until what was decided is durable, and until the jobs that waited for it are released."""
        self.runtime.store.change_durably(lambda change: None)
        self.runtime.store.change(lambda change: None)

    def call(
        self, role: Role, method: str, path: str, body: Mapping[str, Any] | None = None, **query: str
    ) -> Reply:
        return self.api.handle(Call(method, f"/v1/{path}", role, query, body or {}))

    def ask(self, method: str, path: str, body: Mapping[str, Any] | None = None, **query: str) -> Any:
        """Call as a person; fail the test when the answer is a refusal."""
        return self._expect(self.call(Role.OPERATOR, method, path, body, **query))

    def request(self, name: str, **values: Any) -> str:
        body = {
            "project": "web-shop",
            "title": name,
            "text": "do it",
            "done_when": "it works",
            "request_id": name,
        }
        self.ask("POST", "requests", {**body, "areas": [name], **values})
        return f"request/{name}"

    def join(
        self, machine: str = "machine-a", holding: list[Any] | None = None, **measured: float
    ) -> "Worker":
        body = {"boot_id": "boot", "worker_version": "1", "measured": measured, "holding": holding or []}
        reply = self._expect(self.call(Role.WORKER, "POST", f"machines/{machine}/join", body))
        return Worker(self, machine, reply)

    def rows(self, query: str, *values: Any) -> list[dict[str, Any]]:
        with self.runtime.store.database.read() as connection:
            return [dict(row) for row in connection.execute(query, values)]

    def stage(self, subject: str) -> str:
        return str(self.rows("SELECT stage FROM subjects WHERE id = ?", subject)[0]["stage"])

    @staticmethod
    def _expect(reply: Reply) -> Any:
        if reply.status >= 300:
            raise AssertionError(f"{reply.status}: {reply.body}")
        return reply.body


class Worker:
    """The worker of one machine, reduced to the calls it makes."""

    def __init__(self, world: World, machine: str, joined: Mapping[str, Any]) -> None:
        self.world = world
        self.machine = machine
        self.joined = joined
        self.held: dict[str, dict[str, Any]] = {}
        self.holds: dict[str, str] = {}
        """Answers of the owner of its machine."""

    def claim(self, **free: float) -> list[dict[str, Any]]:
        body = {"worker_session": self.joined["worker_session"], "free": free, "wait_s": 0}
        reply = self.world.call(Role.WORKER, "POST", f"machines/{self.machine}/claim", body)
        jobs: list[dict[str, Any]] = World._expect(reply)["jobs"]
        self.held |= {job["token"]: job for job in jobs}
        return jobs

    def send(self, **body: Any) -> Reply:
        values = {
            "worker_session": self.joined["worker_session"],
            "measured": {},
            "holding": list(self.held),
            "holds": self.holds,
            **body,
        }
        return self.world.call(Role.WORKER, "POST", f"machines/{self.machine}/sync", values)

    def sync(self, **body: Any) -> Any:
        reply = World._expect(self.send(**body))
        for result in body.get("results", ()):
            if result["key"] in reply["accepted"]:
                self.held.pop(result["token"], None)
        return reply

    def finish(self, job: Mapping[str, Any], cause: str = "ok", **values: Any) -> Any:
        return self.sync(results=[make_result(job, cause, **values)])


def make_result(job: Mapping[str, Any], cause: str = "ok", **values: Any) -> dict[str, Any]:
    return {"key": job["key"], "token": job["token"], "cause": cause, **values}


class WorldTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def make_world(self, **changes: Any) -> World:
        world = World(self.folder, make_configuration(self.folder, **changes))
        self.addCleanup(lambda: world.stop())
        return world


class WorldItselfTest(WorldTest):
    def test_an_idle_factory_comes_to_rest(self) -> None:
        world = self.make_world()
        world.run()
        self.assertEqual(world.cycles.run(), 0)


if __name__ == "__main__":
    unittest.main()

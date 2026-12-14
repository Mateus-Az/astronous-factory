"""A machine whose owner needs it gets no new work, says why, and gets work again afterwards."""

import unittest
from dataclasses import replace
from typing import Any

from astronous.config.model import Machine
from astronous.coordinator.orders import Order, choose_machine
from astronous.coordinator.snapshot import read_fleet
from astronous.coordinator.store import Change
from astronous.engine.actions import Action, ActionKind
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import Worker, World, WorldTest, commit, make_configuration

ASK = ("ask-owner",)
BUSY = "its owner uses it"


class HoldTest(WorldTest):
    def make_shared(self, **hold: tuple[str, ...]) -> World:
        """The gate takes a `gpu`, and the owner may keep what `hold` names."""
        configuration = make_configuration(self.folder)
        gate = replace(configuration.gates["fast"], uses={"cpu": 1, "gpu": 1})
        capacity = {"agent": 20, "cpu": 16, "gpu": 1}
        found = {name: Machine(name, capacity, hold=hold) for name in ("machine-a", "machine-b")}
        return self.make_world(machines=found, gates={**configuration.gates, "fast": gate})

    def machine(self, world: World) -> dict[str, str]:
        found: dict[str, str] = world.ask("GET", "status")["machines"][0]
        return found

    def tell(self, worker: Worker, **holds: str) -> Any:
        """Let the worker report, now and with every heartbeat, what the owner answers."""
        worker.holds = holds
        return worker.sync()

    def test_held_resource_waits_while_other_work_goes_on(self) -> None:
        world = self.make_shared(gpu=ASK)
        worker = world.join()
        self.tell(worker, gpu=BUSY)
        observe_base(worker)
        world.request("cart")
        build = only_job(self, world, worker)
        worker.finish(build, commit=commit(1), output={"status": "delivered"})
        world.run()
        self.assertEqual(worker.claim(), [])
        self.assertEqual(self.machine(world)["reason"], f"no new work for gpu: on hold: {BUSY}")
        self.assertIn(f"gpu: on hold: {BUSY}", world.ask("GET", "status")["oldest_wait"]["reason"])
        self.tell(worker, gpu="")
        self.assertEqual(only_job(self, world, worker)["spec"]["job"], "gate")
        self.assertEqual(self.machine(world)["reason"], "")

    def test_hold_of_all_stops_every_new_job_and_none_that_runs(self) -> None:
        world = self.make_shared(all=ASK)
        worker = world.join()
        self.tell(worker, all="")
        observe_base(worker)
        world.request("cart")
        only_job(self, world, worker)
        world.request("checkout")
        self.assertEqual(self.tell(worker, all=BUSY)["stop"], [])
        world.run()
        self.assertEqual(worker.claim(), [])
        self.assertEqual(self.machine(world)["reason"], f"on hold: {BUSY}")
        self.tell(worker, all="")
        self.assertEqual(only_job(self, world, worker)["spec"]["subject"], "request/checkout")

    def test_machine_that_did_not_ask_its_owner_yet_is_held(self) -> None:
        world = self.make_shared(all=ASK)
        worker = world.join()
        observe_base(worker)
        world.request("cart")
        world.run()
        self.assertEqual(worker.claim(), [])
        self.assertEqual(self.machine(world)["reason"], "on hold: its owner was not asked yet")

    def test_job_without_an_offer_goes_to_a_machine_that_takes_work(self) -> None:
        world = self.make_shared(all=ASK)
        self.tell(world.join("machine-a"), all=BUSY)
        self.tell(world.join("machine-b"), all="")
        action = Action("batch/b-1/merge:base/e1/-/a1", ActionKind.MERGE, "batch/b-1", "B19")

        def choose(change: Change) -> str:
            fleet = read_fleet(change.connection, world.configuration, world.now)
            return choose_machine(Order(change, action, "web-shop", 1), fleet)

        self.assertEqual(world.runtime.store.change(choose), "machine-b")

    def test_answers_must_be_texts_by_name(self) -> None:
        worker = self.make_shared(gpu=ASK).join()
        self.assertEqual(worker.send(holds={"gpu": 1}).status, 400)
        self.assertEqual(worker.send(holds=["gpu"]).status, 400)


if __name__ == "__main__":
    unittest.main()

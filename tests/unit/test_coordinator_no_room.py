"""A machine without room means "not now": the request keeps its tries and no account is paused."""

import unittest
from dataclasses import replace

from astronous.config.model import Account
from astronous.engine.flow import DEFAULT_FLOW, Flow
from astronous.engine.flow_parser import parse_flow
from tests.unit.test_coordinator_world import FLOW, Worker, World, WorldTest


class NoRoomTest(WorldTest):
    def open(self, flow: Flow) -> tuple[World, Worker]:
        accounts = {"account-a": Account("account-a", "provider-a", "", ("machine-a",), 30, True)}
        world = self.make_world(flows={"standard": flow}, accounts=accounts)
        world.request("one")
        return world, world.join()

    def find_no_room_twice(self, world: World, worker: Worker) -> None:
        for _ in range(2):
            world.run()
            (job,) = worker.claim()
            worker.finish(job, "launch", not_before_s=300.0)
            world.run()
            self.assertEqual(worker.claim(), [])
            world.now += 301.0
            worker.sync()
        world.run()

    def test_two_endings_without_room_do_not_exhaust_two_attempts(self) -> None:
        source = DEFAULT_FLOW.read_text(encoding="utf-8").replace("attempts: 3", "attempts: 2")
        world, worker = self.open(parse_flow(source))
        self.find_no_room_twice(world, worker)
        self.assertEqual([item["spec"]["subject"] for item in worker.claim()], ["request/one"])

    def test_endings_without_room_pause_no_account(self) -> None:
        world, worker = self.open(replace(FLOW, limits=replace(FLOW.limits, fast_failures=2)))
        self.find_no_room_twice(world, worker)
        (account,) = world.ask("GET", "status")["accounts"]
        self.assertFalse(account["paused_until"])
        self.assertEqual(world.ask("GET", "questions")["items"], [])


if __name__ == "__main__":
    unittest.main()

"""An account whose runs fail at once is paused, asked about once, and costs no request its tries."""

import unittest
from dataclasses import replace
from typing import Any

from astronous.config.model import Account
from astronous.engine.flow import DEFAULT_FLOW
from astronous.engine.flow_parser import parse_flow
from tests.unit.test_coordinator_world import FLOW, Worker, World, WorldTest


class FailingAccountTest(WorldTest):
    def test_the_flow_file_takes_the_window_as_a_duration(self) -> None:
        source = DEFAULT_FLOW.read_text(encoding="utf-8")
        source = source.replace("limits:\n", "limits:\n  fast_failures: 3\n  fast_failure: 2m\n")
        limits = parse_flow(source).limits
        self.assertEqual((limits.fast_failures, limits.fast_failure), (3, 120.0))

    def open(self, fast_failures: int = 3, names: tuple[str, ...] = ("account-a",)) -> tuple[World, Worker]:
        flow = replace(FLOW, limits=replace(FLOW.limits, fast_failures=fast_failures))
        accounts = {name: Account(name, "provider-a", "", ("machine-a",), 30, True) for name in names}
        world = self.make_world(flows={"standard": flow}, accounts=accounts)
        world.request("one")
        return world, world.join()

    def attempt(self, world: World, worker: Worker, cause: str = "invalid_output", took: float = 20.0) -> Any:
        """Let the next job run for `took` seconds and fail; return it."""
        world.now += 200.0  # past the wait before a third try
        worker.sync()
        world.run()
        (job,) = worker.claim()
        world.now += took
        worker.finish(job, cause)
        world.now += 1.0
        world.run()
        return job

    def account(self, world: World, name: str = "account-a") -> dict[str, Any]:
        return next(item for item in world.ask("GET", "status")["accounts"] if item["id"] == name)

    def questions(self, world: World) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = world.ask("GET", "questions")["items"]
        return found

    def test_fast_identical_failures_pause_the_account_and_ask_once(self) -> None:
        world, worker = self.open()
        for _ in range(3):
            self.attempt(world, worker)
        shown = self.account(world)
        self.assertEqual(shown["state"], "paused")
        self.assertIn("invalid_output 3 times", shown["reason"])
        (question,) = self.questions(world)
        self.assertEqual(question["subject"], "account/account-a")
        self.assertEqual(world.stage("request/one"), "build")

    def test_the_request_is_placed_elsewhere_with_all_its_tries(self) -> None:
        world, worker = self.open(names=("account-a", "account-b"))
        used = [self.attempt(world, worker)["spec"]["account"] for _ in range(3)]
        self.assertEqual(used, [used[0]] * 3)
        other = [self.attempt(world, worker)["spec"]["account"] for _ in range(2)]
        self.assertNotIn(used[0], other)
        self.assertEqual(world.stage("request/one"), "build")

    def count_after(self, **second: Any) -> str:
        world, worker = self.open()
        self.attempt(world, worker)
        self.attempt(world, worker, **second)
        self.attempt(world, worker)
        return str(self.account(world)["state"])

    def test_a_slow_failure_resets_the_count(self) -> None:
        self.assertEqual(self.count_after(took=61.0), "enabled")

    def test_a_different_failure_resets_the_count(self) -> None:
        self.assertEqual(self.count_after(cause="exit"), "enabled")

    def test_a_resumed_account_starts_counting_from_zero(self) -> None:
        world, worker = self.open()
        for _ in range(3):
            self.attempt(world, worker)
        world.ask("POST", "accounts/account-a/resume", {"by": "owner"})
        self.attempt(world, worker)
        self.assertEqual(self.account(world)["state"], "enabled")

    def test_a_run_already_under_way_costs_no_try_either(self) -> None:
        world, worker = self.open(fast_failures=1)
        world.request("two")
        world.run()
        jobs = worker.claim()
        self.assertEqual(len(jobs), 2)
        world.now += 20.0
        for job in jobs:
            worker.finish(job, "invalid_output")
        world.run()
        self.assertEqual(len(self.questions(world)), 1)
        kept = world.rows("SELECT not_before > ended_at AS given FROM jobs WHERE status = 'failed'")
        self.assertEqual([row["given"] for row in kept], [1, 1])

    def test_nothing_is_paused_unless_the_flow_asks_for_it(self) -> None:
        world, worker = self.open(fast_failures=0)
        for _ in range(3):
            self.attempt(world, worker)
        self.assertEqual(self.account(world)["state"], "enabled")
        self.assertEqual(world.stage("request/one"), "escalated")


if __name__ == "__main__":
    unittest.main()

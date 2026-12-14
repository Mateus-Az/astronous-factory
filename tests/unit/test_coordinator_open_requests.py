"""A project finishes what it started: how many requests may be open, which count, and who goes first."""

import unittest
from typing import Any

from tests.unit.test_coordinator_flow import observe_base
from tests.unit.test_coordinator_operator import ConfiguredWorldTest
from tests.unit.test_coordinator_world import Worker, commit

OPEN = "open_requests:web-shop"
DELIVERED = {"status": "delivered"}
BLOCKED = {"status": "blocked", "question": "which one?"}


class OpenRequestsTest(ConfiguredWorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.set_limit(2)
        self.worker = self.world.join()
        observe_base(self.worker)

    def set_limit(self, limit: int) -> None:
        self.document["projects"]["web-shop"]["limits"]["open_requests"] = limit
        self.assertEqual(self.reload().status, 200)

    def submit(self, *names: str) -> None:
        for name in names:
            self.pass_time(1)
            self.world.request(name)
        self.world.run()

    def pass_time(self, seconds: float) -> None:
        self.world.now += seconds
        self.worker.sync()

    def builders(self, worker: Worker | None = None) -> dict[str, dict[str, Any]]:
        self.world.run()
        jobs = (worker or self.worker).claim()
        return {job["spec"]["subject"].partition("/")[2]: job for job in jobs if "builder" in job["key"]}

    def cancel(self, name: str) -> None:
        version = self.world.ask("GET", f"requests/{name}")["version"]
        self.world.ask("POST", f"requests/{name}/cancel", {"version": version, "reason": "not needed"})
        self.world.run()

    def open_now(self) -> int:
        return self.world.runtime.memory.pools.used().get(OPEN, 0)

    def test_one_cycle_opens_no_more_than_the_limit_and_says_why(self) -> None:
        self.submit("one", "two", "three", "four")
        self.assertEqual(sorted(self.builders()), ["one", "two"])
        self.assertEqual((self.world.stage("request/three"), self.open_now()), ("queue", 2))
        expected = f"{OPEN} is full (2); an open request has to end before another one starts"
        self.assertIn(expected, self.world.ask("GET", "requests/three")["reason"])
        self.assertIn(expected, self.world.ask("GET", "requests/three/explain")["held"])
        pool = {"name": OPEN, "used": 2, "limit": 2, "reason": ""}
        self.assertIn(pool, self.world.ask("GET", "status")["pools"])

    def test_request_between_two_agents_stays_open_until_it_ends(self) -> None:
        self.submit("one", "two", "three")
        jobs = self.builders()
        self.worker.finish(jobs["one"], commit=commit(1), output=DELIVERED)
        self.worker.finish(jobs["two"], output=BLOCKED)
        self.assertEqual((self.builders(), self.open_now()), ({}, 2))
        self.cancel("two")
        self.assertEqual((sorted(self.builders()), self.open_now()), (["three"], 2))

    def test_start_that_the_machine_could_not_make_opens_nothing(self) -> None:
        self.set_limit(1)
        self.submit("one", "two")
        self.worker.finish(self.builders()["one"], "launch", output={"reason": "no disk"})
        self.assertEqual(self.open_now(), 0)
        self.assertEqual((sorted(self.builders()), self.open_now()), (["two"], 1))
        self.pass_time(120)
        self.assertEqual(self.builders(), {})
        self.assertIn(OPEN, self.world.ask("GET", "requests/one")["reason"])

    def test_launch_failure_of_a_later_round_does_not_close_the_request(self) -> None:
        self.submit("one")
        self.worker.finish(self.builders()["one"], "crash")
        self.pass_time(120)
        self.worker.finish(self.builders()["one"], "launch", output={"reason": "no disk"})
        self.assertEqual(self.open_now(), 1)

    def test_lower_limit_never_stops_what_started(self) -> None:
        self.submit("one", "two", "three")
        jobs = self.builders()
        self.set_limit(1)
        for job in jobs.values():
            self.worker.finish(job, "crash")
        self.pass_time(120)
        self.assertEqual((sorted(self.builders()), self.open_now()), (["one", "two"], 2))
        self.cancel("one")
        self.worker.finish(next(iter(self.worker.held.values())), "stopped")
        self.assertEqual(self.builders(), {})

    def test_raised_limit_wakes_the_queue(self) -> None:
        self.submit("one", "two", "three")
        self.assertEqual(len(self.builders()), 2)
        self.set_limit(3)
        self.assertEqual(sorted(self.builders()), ["three"])

    def test_limit_survives_a_restart(self) -> None:
        self.submit("one", "two", "three")
        jobs = self.builders()
        self.worker.finish(jobs["one"], commit=commit(1), output=DELIVERED)
        self.world.run()
        self.world.configuration = self.world.runtime.active.configuration
        self.world.stop()
        self.world.start()
        self.assertEqual(self.open_now(), 2)
        worker = self.world.join(holding=[{"key": jobs["two"]["key"], "token": jobs["two"]["token"]}])
        self.assertEqual((self.builders(worker), self.open_now()), ({}, 2))
        self.assertEqual(self.world.stage("request/three"), "queue")

    def test_request_that_came_back_goes_before_one_that_never_started(self) -> None:
        self.set_limit(9)
        self.document["factory"]["limits"]["agents"] = 1
        self.assertEqual(self.reload().status, 200)
        self.submit("one", "two", "three")
        self.worker.finish(self.builders()["one"], output=BLOCKED)
        self.assertEqual(sorted(self.builders()), ["two"])
        self.pass_time(5)
        question = self.world.ask("GET", "questions")["items"][0]
        path = f"questions/{question['id'].replace('/', '%2F')}/answer"
        self.world.ask("POST", path, {"answer": "retry", "by": "owner", "basis": question["basis"]})
        self.world.run()
        self.assertEqual(self.world.stage("request/one"), "queue")
        self.worker.finish(next(iter(self.worker.held.values())), output=BLOCKED)
        self.assertEqual(sorted(self.builders()), ["one"])

    def test_replay_agrees_about_who_waited_and_who_started(self) -> None:
        self.submit("one", "two", "three")
        self.builders()
        self.cancel("one")
        self.worker.finish(next(iter(self.worker.held.values())), "stopped")
        self.world.run()
        for name in ("one", "two", "three"):
            items = self.world.ask("GET", f"requests/{name}/replay")["items"]
            self.assertTrue(items and all(item["same"] for item in items), items)

    def test_freed_place_does_not_wake_a_queue_that_may_not_open_more(self) -> None:
        self.submit(*(f"r{number:02}" for number in range(40)))
        job = self.builders()["r00"]
        self.worker.finish(job, commit=commit(1), output=DELIVERED)
        looked_at = 0
        while count := self.world.cycles.run():
            looked_at += count
        self.assertLess(looked_at, 8)


if __name__ == "__main__":
    unittest.main()

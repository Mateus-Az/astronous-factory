"""A person pauses a project and puts its queue in order."""

import unittest

from astronous.coordinator.api import Role
from astronous.coordinator.fairness import SECONDS_PER_POINT
from astronous.coordinator.project_queue import rank
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest

PROJECT = "projects/web-shop"


class RankTest(unittest.TestCase):
    def assert_starts_in_order(self, arrivals: list[float]) -> None:
        priorities = rank(arrivals)
        turns = [since - item * SECONDS_PER_POINT for since, item in zip(arrivals, priorities, strict=True)]
        self.assertEqual(turns, sorted(set(turns)), priorities)
        shown = [(-item, since) for since, item in zip(arrivals, priorities, strict=True)]
        self.assertEqual(shown, sorted(shown), priorities)

    def test_any_order_holds_for_the_scheduler_and_for_the_board(self) -> None:
        for arrivals in (
            [0.0, 60.0, 120.0],
            [120.0, 60.0, 0.0],
            [0.0, 900_000.0, 5.0, 5.0, 1800.0],
            [7.0],
            [],
        ):
            with self.subTest(arrivals=arrivals):
                self.assert_starts_in_order(arrivals)

    def test_an_order_by_arrival_needs_no_priority(self) -> None:
        self.assertEqual(rank([0.0, 60.0, 120.0]), [0, 0, 0])


class ProjectQueueTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def pause(self) -> None:
        self.world.ask("POST", f"{PROJECT}/pause", {"by": "ana", "reason": "tonight"})

    def test_a_paused_project_starts_nothing_until_it_is_resumed(self) -> None:
        self.pause()
        self.world.request("cart")
        self.world.run()
        self.assertEqual(self.worker.claim(), [])
        board = self.world.ask("GET", "board")
        self.assertTrue(board["projects"][0]["paused"])
        self.world.ask("POST", f"{PROJECT}/resume", {"by": "ana"})
        self.assertEqual(only_job(self, self.world, self.worker)["key"].split("/")[1], "cart")
        self.assertFalse(self.world.ask("GET", "board")["projects"][0]["paused"])

    def test_the_first_of_the_order_starts_first(self) -> None:
        self.pause()
        for name in ("cart", "menu", "login", "late"):
            self.world.request(name)
            self.world.now += 4000
        self.world.run()
        self.world.ask("POST", f"{PROJECT}/order", {"by": "ana", "requests": ["login", "cart", "menu"]})
        cards = self.world.ask("GET", "board")["cards"]
        self.assertEqual([card["id"] for card in cards], ["login", "cart", "menu", "late"])
        self.worker = self.world.join()
        observe_base(self.worker)
        self.world.ask("POST", f"{PROJECT}/resume", {"by": "ana"})
        self.world.run()
        self.assertEqual(self.worker.claim()[0]["key"].split("/")[1], "login")

    def test_a_request_of_nobody_is_refused(self) -> None:
        body = {"by": "ana", "requests": ["ghost"]}
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", f"{PROJECT}/order", body).status, 404)

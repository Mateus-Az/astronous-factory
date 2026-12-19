"""A person pauses a project and puts its queue in order."""

import unittest
from dataclasses import replace

from astronous.coordinator.api import Role
from astronous.coordinator.fairness import SECONDS_PER_POINT
from astronous.coordinator.project_queue import rank
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest, make_configuration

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


class ProjectOfSeveralRepositoriesTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        shop = make_configuration(self.folder).projects["web-shop"]
        names = ("shop-web", "shop-api")
        self.world = self.make_world(
            projects={name: replace(shop, name=name, group="shop") for name in names}
        )

    def test_a_pause_by_the_name_of_the_project_reaches_every_repository(self) -> None:
        for action, paused in (("pause", True), ("resume", False)):
            self.world.ask("POST", f"projects/shop/{action}", {"by": "ana"})
            board = self.world.ask("GET", "board")
            self.assertEqual(
                [(item["id"], item["group"], item["paused"]) for item in board["projects"]],
                [("shop-api", "shop", paused), ("shop-web", "shop", paused)],
            )

    def test_a_request_must_name_the_repository(self) -> None:
        cart = {"project": "shop", "title": "Cart", "text": "Add a cart", "done_when": "it works"}
        reply = self.world.call(Role.OPERATOR, "POST", "requests", cart)
        self.assertEqual(reply.status, 400)
        self.assertIn("name one: shop-web, shop-api", str(reply.body))


class AccountsOfAProjectTest(WorldTest):
    def start_with(self, accounts: tuple[str, ...]) -> list[str]:
        """Return the accounts that start a request of a project that allows only `accounts`."""
        configuration = make_configuration(self.folder)
        first = configuration.accounts["account-a"]
        world = self.make_world(
            accounts={name: replace(first, name=name) for name in ("account-a", "account-b")},
            projects={"web-shop": replace(configuration.projects["web-shop"], accounts=accounts)},
        )
        worker = world.join()
        observe_base(worker)
        for name in ("cart", "login", "search"):
            world.request(name)
        world.run()
        return sorted({row["account"] for row in world.rows("SELECT account FROM jobs") if row["account"]})

    def test_only_the_accounts_of_the_project_work_on_it(self) -> None:
        self.assertEqual(self.start_with(("account-b",)), ["account-b"])

    def test_without_a_list_every_account_may_work(self) -> None:
        self.assertEqual(self.start_with(()), ["account-a", "account-b"])

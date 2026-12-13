"""Quota readings decide between accounts: the one with the most room first, and none above its declared ceiling."""

import unittest
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from astronous.cli import render
from astronous.config.model import Account
from tests.unit.test_coordinator_world import Worker, World, WorldTest

HOUR, DAY = 3600.0, 86400.0


class QuotaTest(WorldTest):
    def open(self, ceilings: Mapping[str, float] | None = None) -> tuple[World, Worker]:
        accounts = {
            name: Account(name, "provider-a", "", ("machine-a",), 30, True, ceilings or {})
            for name in ("account-a", "account-b")
        }
        world = self.make_world(accounts=accounts)
        return world, world.join()

    def read(self, world: World, worker: Worker, age_s: float = 0.0, **used: float) -> None:
        """Report the week of each account, which renews in two days."""
        worker.sync(
            accounts=[
                {"id": name.replace("_", "-"), "windows": {"week": self.week(world, percent, age_s)}}
                for name, percent in used.items()
            ]
        )

    @staticmethod
    def week(world: World, used: float, age_s: float = 0.0) -> dict[str, Any]:
        return {"used_percent": used, "resets_at": world.now + 2 * DAY, "age_s": age_s}

    def build(self, world: World, worker: Worker, name: str) -> str:
        world.request(name)
        world.run()
        (job,) = worker.claim()
        return str(job["spec"]["account"])

    def account(self, world: World, name: str = "account-a") -> dict[str, Any]:
        return next(item for item in world.ask("GET", "status")["accounts"] if item["id"] == name)

    def test_new_work_goes_to_the_account_with_the_most_room(self) -> None:
        world, worker = self.open()
        self.read(world, worker, account_a=47.0, account_b=15.0)
        self.assertEqual([self.build(world, worker, f"r{n}") for n in range(3)], ["account-b"] * 3)

    def test_without_a_reading_it_works_as_before_and_status_says_so(self) -> None:
        world, worker = self.open()
        self.assertEqual(self.build(world, worker, "cart"), "account-a")
        self.assertEqual(self.account(world)["quota"], [])
        self.assertIn("no quota reading", render.overview(world.ask("GET", "status"), world.now))

    def test_account_above_its_ceiling_takes_no_work_until_the_window_renews(self) -> None:
        world, worker = self.open({"week": 85.0})
        self.read(world, worker, account_a=85.0, account_b=90.0)
        world.request("cart")
        world.run()
        self.assertEqual(worker.claim(), [])
        found = self.account(world)
        self.assertEqual((found["state"], found["reason"]), ("enabled", "week at 85%, its ceiling is 85%"))
        self.assertIn("week 85% of 85%", render.overview(world.ask("GET", "status"), world.now))
        self.read(world, worker, account_a=2.0)
        world.run()
        self.assertEqual([job["spec"]["account"] for job in worker.claim()], ["account-a"])

    def test_renewal_opens_the_account_also_when_nobody_reads_again(self) -> None:
        world, worker = self.open({"week": 85.0})
        self.read(world, worker, account_a=99.0, account_b=99.0)
        world.now += 2 * DAY + 1
        worker.sync()
        self.assertEqual(self.account(world)["reason"], "")
        self.assertEqual(self.build(world, worker, "cart"), "account-a")

    def test_room_is_measured_from_the_ceiling_of_each_account(self) -> None:
        world, worker = self.open()
        accounts = dict(world.configuration.accounts)
        accounts["account-a"] = replace(accounts["account-a"], ceilings={"week": 50.0})
        world.stop()
        world.configuration = replace(world.configuration, accounts=accounts)
        world.start()
        worker = world.join()
        self.read(world, worker, account_a=40.0, account_b=60.0)
        self.assertEqual(self.build(world, worker, "cart"), "account-b")

    def test_task_keeps_its_account_until_the_ceiling(self) -> None:
        world, worker = self.open({"week": 85.0})
        world.request("cart")
        world.run()
        (first,) = worker.claim()
        for used, expected in ((80.0, "account-a"), (86.0, "account-b")):
            self.read(world, worker, account_a=used, account_b=10.0)
            worker.finish(first, "invalid_output", session="talk-1")
            world.now += HOUR
            worker.sync()
            world.run()
            (first,) = worker.claim()
            self.assertEqual(first["spec"]["account"], expected)

    def test_older_reading_of_another_machine_changes_nothing(self) -> None:
        world, worker = self.open()
        self.read(world, worker, account_a=47.0)
        self.read(world, worker, age_s=600.0, account_a=10.0)
        self.assertEqual(self.account(world)["used_percent"], 47.0)

    def test_reading_without_a_reset_expires_so_that_the_account_is_not_closed_for_ever(self) -> None:
        world, worker = self.open()
        worker.sync(accounts=[{"id": "account-a", "windows": {"week": {"used_percent": 100}}}])
        self.assertIn("its ceiling is 100%", self.account(world)["reason"])
        world.now += HOUR
        self.assertEqual((self.account(world)["reason"], self.account(world)["quota"]), ("", []))

    def test_malformed_reading_is_refused(self) -> None:
        _, worker = self.open()
        for windows in (
            [],
            {"week": 47},
            {"week": {}},
            {"week": {"used_percent": -1}},
            {"week": {"used_percent": "x"}},
        ):
            with self.subTest(windows):
                reply = worker.send(accounts=[{"id": "account-a", "windows": windows or [1]}])
                self.assertEqual(reply.status, 400)


if __name__ == "__main__":
    unittest.main()

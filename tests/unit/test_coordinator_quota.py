"""Quota readings decide between accounts: the one with the most room first, and none above its declared ceiling."""

import unittest
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from astronous.cli import render
from astronous.config.model import Account, Adapter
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

    def open_with_week_length(self) -> tuple[World, Worker]:
        week = {"used": "used", "length": "7d"}
        settings = {
            "start": ["agent-cli"],
            "quota_reading": {"command": ["limits"], "windows": {"week": week}},
        }
        world = self.make_world(adapters={"events": Adapter("events", settings)})
        return world, world.join()

    def note(self, world: World, worker: Worker, used: float, days_to_reset: float) -> None:
        week = {"used_percent": used, "resets_at": world.now + days_to_reset * DAY}
        worker.sync(accounts=[{"id": "account-a", "windows": {"week": week}}])

    def window(self, world: World) -> dict[str, Any]:
        (found,) = self.account(world)["quota"]
        return dict(found)

    def stored_shares(self, world: World) -> list[float]:
        rows = world.rows("SELECT used_percent FROM quota_readings ORDER BY read_at")
        return [row["used_percent"] for row in rows]

    def test_use_faster_than_lasts_until_the_reset_is_reported_as_watch(self) -> None:
        world, worker = self.open_with_week_length()
        self.note(world, worker, 68.0, 4.9)
        found = self.window(world)
        self.assertEqual(found["forecast"], "watch")
        self.assertEqual((found["pace_percent_per_day"], found["allowed_percent_per_day"]), (32.4, 6.5))
        self.assertAlmostEqual(found["ends_at"], world.now + 23.72 * HOUR, delta=1)
        shown = render.overview(world.ask("GET", "status"), world.now)
        self.assertIn("32.4%/day, 6.5%/day lasts, ends in 23h 43m", shown)

    def test_pace_that_lasts_reports_no_end(self) -> None:
        world, worker = self.open_with_week_length()
        self.note(world, worker, 10.0, 2.0)
        found = self.window(world)
        self.assertEqual((found["forecast"], found["ends_at"]), ("ok", None))

    def test_without_a_length_or_a_series_the_pace_is_unknown(self) -> None:
        world, worker = self.open()
        self.note(world, worker, 68.0, 4.9)
        found = self.window(world)
        self.assertEqual((found["forecast"], found["pace_percent_per_day"]), ("unknown", None))
        self.assertNotIn("/day", render.overview(world.ask("GET", "status"), world.now))

    def test_only_a_changed_share_adds_a_row_to_the_series(self) -> None:
        world, worker = self.open()
        for used in (50.0, 51.0, 51.0):
            self.note(world, worker, used, 2.0)
            world.now += HOUR
        self.assertEqual(self.stored_shares(world), [50.0, 51.0])

    def test_a_flat_stretch_before_a_rise_counts_in_the_pace(self) -> None:
        world, worker = self.open()
        resets_at = world.now + 6 * DAY
        for later, used in ((0.0, 50.0), (23 * HOUR + 1200, 51.0), (2400.0, 53.0)):
            world.now += later
            self.note(world, worker, used, (resets_at - world.now) / DAY)
        self.assertEqual(self.window(world)["pace_percent_per_day"], 12.0)

    def test_a_renewal_that_leaves_the_share_equal_starts_the_series_again(self) -> None:
        world, worker = self.open()
        self.note(world, worker, 5.0, 1.0)
        world.now += 2 * DAY
        resets_at = world.now + 7 * DAY
        for used in (5.0, 8.0):
            self.note(world, worker, used, (resets_at - world.now) / DAY)
            world.now += HOUR
        self.assertEqual(self.stored_shares(world), [5.0, 5.0, 8.0])
        self.assertEqual(self.window(world)["pace_percent_per_day"], 72.0)

    def test_the_share_held_through_a_long_flat_stretch_is_not_forgotten(self) -> None:
        world, worker = self.open()
        self.note(world, worker, 50.0, 30.0)
        world.now += 15 * DAY
        worker = world.join()
        self.note(world, worker, 51.0, 15.0)
        self.assertEqual(self.stored_shares(world), [50.0, 51.0])
        self.assertEqual(self.window(world)["pace_percent_per_day"], 4.0)

    def test_the_end_is_counted_from_the_moment_of_the_reading(self) -> None:
        world, worker = self.open_with_week_length()
        week = {"used_percent": 68.0, "resets_at": world.now + 4.9 * DAY, "age_s": 10 * HOUR}
        worker.sync(accounts=[{"id": "account-a", "windows": {"week": week}}])
        ends_at = world.now - 10 * HOUR + 32 / 68 * 40.4 * HOUR
        for _ in range(2):
            self.assertAlmostEqual(self.window(world)["ends_at"], ends_at, delta=18)
            world.now += HOUR
        world.now += DAY
        self.assertEqual(self.window(world)["ends_at"], world.now)

    def test_series_of_readings_tells_the_pace_without_a_length(self) -> None:
        world, worker = self.open()
        resets_in = 2.0
        for used in (50.0, 53.0):
            self.note(world, worker, used, resets_in)
            world.now += HOUR
            resets_in -= HOUR / DAY
        self.assertEqual(self.window(world)["pace_percent_per_day"], 72.0)

    def test_rows_older_than_two_weeks_are_forgotten(self) -> None:
        world, worker = self.open()
        self.note(world, worker, 50.0, 2.0)
        world.now += 15 * DAY
        worker = world.join()
        self.note(world, worker, 3.0, 2.0)
        self.assertEqual(self.stored_shares(world), [3.0])

    def test_database_of_the_previous_version_still_opens(self) -> None:
        world, worker = self.open()
        self.read(world, worker, account_a=47.0)
        world.runtime.store.change(lambda change: change.connection.execute("DROP TABLE quota_readings"))
        world.stop()
        world.start()
        self.assertEqual(self.account(world)["used_percent"], 47.0)
        self.read(world, world.join(), account_a=48.0)
        self.assertEqual(self.stored_shares(world), [48.0])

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

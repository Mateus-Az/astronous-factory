"""What keeps the coordinator fast with thousands of requests: who is woken, what is remembered, how the log ends."""

import tempfile
import threading
import time
import unittest
from collections.abc import Mapping
from pathlib import Path

from astronous.coordinator.database import LOG_PAGES, Database, checkpoint
from astronous.coordinator.fairness import Candidate
from astronous.coordinator.free_places import FreePlaces
from astronous.coordinator.snapshot import REMEMBERED_S, RecentWork
from astronous.coordinator.waiting import Waiter, WaitingList
from astronous.engine.facts import Fact
from tests.unit.test_coordinator_world import WorldTest

MACHINE = "machine:one"
FILL = "INSERT OR REPLACE INTO meta VALUES ('big', hex(zeroblob(?)))"


def make_places(places: int, areas: Mapping[str, int] | None = None) -> FreePlaces:
    """Every project may use one machine with this many places."""
    offer = Fact([{"uses": {MACHINE: 1}}])

    def has_room(uses: Mapping[str, int], used: Mapping[str, int]) -> bool:
        return all(used.get(name, 0) + count <= places for name, count in uses.items())

    return FreePlaces(areas or {}, lambda _: offer, has_room)


def make_list(projects: int, requests: int, area: str = "") -> WaitingList:
    waiting = WaitingList()
    for number in range(projects * requests):
        project = f"project-{number % projects}"
        candidate = Candidate(f"{project}/{number:04d}", project, float(number))
        areas = frozenset({area}) if area and number == 0 else frozenset()
        waiting.add(Waiter(candidate, frozenset({f"offers/builder/{project}"}), areas))
    waiting.reopen()
    return waiting


class WaitingListTest(unittest.TestCase):
    def test_a_place_that_projects_share_wakes_two_and_not_two_of_each(self) -> None:
        self.assertEqual(len(make_list(20, 10).take(100, {}, make_places(1))), 2)

    def test_full_factory_wakes_nobody_and_loses_nobody(self) -> None:
        waiting = make_list(5, 10)
        self.assertEqual(waiting.take(100, {}, make_places(0)), [])
        self.assertEqual(len(waiting.take(100, {}, make_places(50))), 50)
        self.assertEqual(len(waiting), 0)

    def test_request_with_a_busy_area_lets_the_next_one_pass_and_comes_back(self) -> None:
        waiting = make_list(1, 4, area="area:checkout")
        self.assertEqual(
            waiting.take(100, {}, make_places(1, {"area:checkout": 1})), ["project-0/0001", "project-0/0002"]
        )
        self.assertNotIn("project-0/0000", waiting.take(100, {}, make_places(1)))
        waiting.reopen()
        self.assertIn("project-0/0000", waiting.take(100, {}, make_places(1)))

    def test_queue_that_also_needs_a_limit_is_asked_only_when_both_have_room(self) -> None:
        pools = frozenset({"offers/builder/web-shop", "limit/open_requests:web-shop"})
        for in_use, expected in ((1, []), (0, ["r-0", "r-1"])):
            waiting = WaitingList()
            for number in range(9):
                waiting.add(Waiter(Candidate(f"r-{number}", "web-shop", float(number)), pools))
            waiting.reopen()
            places = make_places(1, {"open_requests:web-shop": in_use})
            self.assertEqual(waiting.take(100, {}, places), expected)

    def test_subject_that_waits_again_is_asked_once(self) -> None:
        waiting = make_list(1, 1)
        candidate = Candidate("project-0/0000", "project-0", 0.0)
        waiting.add(Waiter(candidate, frozenset({"offers/builder/project-0"})))
        self.assertEqual(waiting.take(100, {}, make_places(9)), [])
        waiting.reopen()
        self.assertEqual(waiting.take(100, {}, make_places(9)), ["project-0/0000"])


class LogTest(unittest.TestCase):
    def test_long_log_starts_again_although_somebody_always_reads(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder, "state.db"), "boot")
            log, is_over, sizes = Path(folder, "state.db-wal"), threading.Event(), []

            def read() -> None:
                while not is_over.is_set():
                    with database.read() as connection:
                        connection.execute("SELECT key FROM meta").fetchall()
                        time.sleep(0.02)

            readers = [threading.Thread(target=read) for _ in range(8)]
            for reader in readers:
                reader.start()
            for _ in range(4):
                database.writer.execute(FILL, (2100 * LOG_PAGES,))
                checkpoint(database.writer)
                sizes.append(log.stat().st_size)
            is_over.set()
            for reader in readers:
                reader.join()
            database.close()
        self.assertLess(sizes[-1], 1.5 * sizes[0])

    def test_slow_reader_does_not_stop_the_changes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder, "state.db"), "boot")
            with database.read() as slow:
                slow.execute("SELECT * FROM meta").fetchall()
                database.writer.execute(FILL, (2100 * LOG_PAGES,))
                begun = time.monotonic()
                self.assertFalse(checkpoint(database.writer))
                self.assertLess(time.monotonic() - begun, 3)
                database.writer.execute(FILL, (10,))
            self.assertTrue(checkpoint(database.writer))
            self.assertEqual(database.writer.execute("PRAGMA busy_timeout").fetchone()[0], 10_000)
            database.close()


class RecentWorkTest(WorldTest):
    def test_work_of_the_last_hour_is_read_every_few_seconds(self) -> None:
        world = self.make_world()
        world.join()
        recent, database = RecentWork(), world.runtime.store.database
        with database.read() as connection:
            self.assertEqual(recent.read(connection, world.now, 60), {})
        world.request("cart")
        world.run()
        with database.read() as connection:
            self.assertEqual(recent.read(connection, world.now + REMEMBERED_S - 1, 60), {})
            self.assertEqual(len(recent.read(connection, world.now + REMEMBERED_S, 60)), 1)


if __name__ == "__main__":
    unittest.main()

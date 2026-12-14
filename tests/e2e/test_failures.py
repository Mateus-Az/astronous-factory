"""What breaks in real life, and what must be true afterwards: the work lands once, and nobody had to repair it."""

import time
import unittest
from pathlib import Path

from tests.e2e.projects import GAME, LIBRARY, WEB_SITE, Json
from tests.e2e.world import World

NEWS: Json = {"write": {"pages/news.html": "<h1>News</h1>\n<p>The tulips are here.</p>\n"}}
WEEK: Json = {"write": {"week.py": "DAYS = 7\n"}}


class FailureTest(unittest.TestCase):
    def test_agent_that_crashes_is_started_again(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            world.submit("r-week", "Add the length of a week", {"builder": [{"exit": 3}, WEEK]})
            world.land("r-week")
            self.assertEqual(world.file_on_main("week.py"), "DAYS = 7")
            self.assertEqual(len(world.starts("r-week")), 2)
            self.assertNotIn("rework", world.path("r-week"))

    def test_agent_that_always_crashes_is_shown_to_a_person(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            before = world.main()
            world.submit("r-week", "Add the length of a week", {"builder": [{"exit": 3}]})
            world.answer(world.question("answer_request"), "cancel")
            world.reaches("r-week", "cancelled")
            self.assertEqual(len(world.starts("r-week")), 3)
            self.assertEqual(world.main(), before)

    def test_coordinator_killed_while_an_agent_works_loses_and_repeats_nothing(self) -> None:
        with World(WEB_SITE) as world:
            world.start()
            world.submit("r-news", "Add a news page", {"builder": [{**NEWS, "wait_for": "coordinator-back"}]})
            world.until(lambda: world.starts("r-news"), "the builder to start")
            world.kill("coordinator")
            world.start_coordinator()
            world.script.signal("coordinator-back")
            question = world.question("approve_batch")
            world.kill("coordinator")
            world.start_coordinator()
            world.answer(question, "approve")
            world.reaches("r-news", "main")
            self.assertIn("tulips", world.file_on_main("pages/news.html"))
            self.assertEqual(len(world.starts("r-news")), 1)

    def test_agent_finishes_while_the_coordinator_is_away(self) -> None:
        with World(WEB_SITE) as world:
            world.start()
            world.submit("r-news", "Add a news page", {"builder": [{**NEWS, "wait_for": "coordinator-gone"}]})
            world.until(lambda: world.starts("r-news"), "the builder to start")
            world.kill("coordinator")
            world.script.signal("coordinator-gone")
            world.start_coordinator()
            world.land("r-news")
            self.assertEqual(len(world.starts("r-news")), 1)

    def test_outage_longer_than_the_lease_never_leaves_two_agents_on_one_task(self) -> None:
        with World(WEB_SITE) as world:
            world.start()
            world.submit("r-news", "Add a news page", {"builder": [{"wait_for": "never"}, NEWS]})
            first = world.until(lambda: world.starts("r-news"), "the builder to start")[0]
            world.kill("coordinator")
            world.until(lambda: not Path("/proc", str(first["pid"])).exists(), "the worker to stop its agent")
            world.start_coordinator()
            world.land("r-news")
            self.assertEqual(len(world.starts("r-news")), 2)

    def test_work_of_a_worker_that_disappears_goes_to_another_machine(self) -> None:
        with World(GAME, machines=2) as world:
            world.start("machine-a")
            plays: dict[str, list[Json]] = {"builder": [{"wait_for": "never"}, {"write": {"LEVELS": "1\n"}}]}
            world.submit("r-levels", "Add the first level", plays)
            world.until(lambda: world.starts("r-levels"), "the builder to start")
            world.kill("machine-a")
            world.start_worker("machine-b")
            world.land("r-levels")
            self.assertEqual(world.file_on_main("LEVELS"), "1")
            builds = [job for job in world.jobs("r-levels") if job["account"] and job["status"] != "failed"]
            self.assertEqual(
                [(job["machine"], job["status"]) for job in builds][:2],
                [("machine-a", "lost"), ("machine-b", "finished")],
            )

    def test_worker_that_restarts_finds_its_agent_again(self) -> None:
        with World(GAME) as world:
            world.start()
            plays = {"builder": [{"write": {"LEVELS": "1\n"}, "wait_for": "worker-back"}]}
            world.submit("r-levels", "Add the first level", plays)
            world.until(lambda: world.starts("r-levels"), "the builder to start")
            world.kill("machine-a")
            world.start_worker("machine-a")
            world.script.signal("worker-back")
            world.land("r-levels")
            self.assertEqual(len(world.starts("r-levels")), 1)

    def test_account_without_quota_rests_and_the_other_one_goes_on(self) -> None:
        with World(LIBRARY, accounts=("account-a", "account-b")) as world:
            (world.root / "account-a" / "quota-used-up").touch()
            world.start()
            for number in range(3):
                write = {"write": {f"week_{number}.py": f"DAYS = {7 * number}\n"}}
                world.submit(f"r-{number}", f"Add week {number}", {"builder": [write]})
            world.land("r-0", "r-1", "r-2")
            accounts = {item["id"]: item["state"] for item in world.ask("status")["accounts"]}
            self.assertEqual(accounts, {"account-a": "paused", "account-b": "enabled"})
            used = {start["account"] for n in range(3) for start in world.starts(f"r-{n}")}
            self.assertEqual(used, {"account-a", "account-b"})
            self.assertNotIn("rework", [stage for n in range(3) for stage in world.path(f"r-{n}")])

    def test_changed_flow_decides_only_after_a_person_activates_it(self) -> None:
        with World(WEB_SITE) as world:
            world.use_flow_file()
            world.start()
            world.submit("r-news", "Add a news page", {"builder": [{**NEWS, "wait_for": "flow-loaded"}]})
            world.until(lambda: world.starts("r-news"), "the builder to start")
            world.change_flow("id: R15,", "id: REVIEWED,")
            world.astronous("reload", "--by", "owner")
            world.script.signal("flow-loaded")
            world.land("r-news")
            self.assertIn("R15", world.rules("r-news"))
            self.assertNotIn("REVIEWED", world.rules("r-news"))

            slow = {"write": {"pages/jobs.html": "<h1>Jobs</h1>\n"}, "wait_for": "flow-active"}
            world.submit("r-jobs", "Add a page with jobs", {"builder": [slow]})
            world.until(lambda: world.starts("r-jobs"), "the builder to start")
            world.astronous("activate", "quick", "--by", "owner")
            world.script.signal("flow-active")
            world.land("r-jobs")
            self.assertIn("REVIEWED", world.rules("r-jobs"))
            self.assertEqual(len(world.starts("r-jobs")), 1)

    def test_broken_flow_file_changes_nothing(self) -> None:
        with World(WEB_SITE) as world:
            world.use_flow_file()
            world.start()
            rule = "{id: R15, when: [[gate.result, ==, passed]], to: %s}"
            world.change_flow(rule % "review", rule % "nowhere")
            self.assertIn("nowhere", world.refusal("reload", "--by", "owner"))
            world.submit("r-news", "Add a news page", {"builder": [NEWS]})
            world.land("r-news")

    def test_second_coordinator_and_second_worker_are_refused(self) -> None:
        with World(WEB_SITE) as world:
            world.start()
            world.until(lambda: "active" in world.astronous("status"), "the worker to join")
            self.assertIn("already runs", world.refusal("start"))
            self.assertIn("already runs", world.refusal("worker", "machine-a", "--url", world.url))
            world.submit("r-news", "Add a news page", {"builder": [NEWS]})
            world.land("r-news")

    def test_worker_whose_disk_is_full_waits_until_there_is_room(self) -> None:
        with World(WEB_SITE) as world:
            world.start()
            world.submit("r-news", "Add a news page", {"builder": [{**NEWS, "wait_for": "disk-full"}]})
            world.until(lambda: world.starts("r-news"), "the builder to start")
            spool = world.home / "worker" / "machine-a" / "spool"
            mode = spool.stat().st_mode
            # A folder that takes no file fails like a full disk, without filling the disk of this computer.
            spool.chmod(0o500)
            try:
                world.script.signal("disk-full")
                time.sleep(4)
            finally:
                spool.chmod(mode)
            world.land("r-news")
            self.assertEqual(len(world.starts("r-news")), 1)


if __name__ == "__main__":
    unittest.main()

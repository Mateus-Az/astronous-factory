"""The step after a merge, with a crash of both programs in the middle of it."""

import unittest

from tests.e2e.projects import LIBRARY, PYTHON, Json
from tests.e2e.world import World

PUBLISH = """\
import subprocess, sys, time
from pathlib import Path
channel = Path(sys.argv[1])
head = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout
with (channel / "started").open("a") as stream:
    stream.write(head)
if len((channel / "started").read_text().split()) == 1:
    raise SystemExit("the channel is closed")
while not (channel / "open").exists():
    time.sleep(0.05)
with (channel / "published").open("a") as stream:
    stream.write(head)
"""


class AfterMergeTest(unittest.TestCase):
    def test_step_runs_at_the_merged_commit_and_survives_the_crash_of_both_programs(self) -> None:
        with World(LIBRARY) as world:
            channel = world.root / "channel"
            channel.mkdir()
            world.configuration["gates"]["publish"] = {
                "steps": {"publish": [*PYTHON, "-c", PUBLISH, str(channel)]}
            }
            world.configuration["projects"][LIBRARY.name]["gates"]["after"] = "publish"
            world.write_configuration()
            world.start()
            week: Json = {"write": {"week.py": "DAYS = 7\n"}}
            world.submit("r-week", "Add the length of a week", {"builder": [week]})
            world.land("r-week")

            def commits(name: str) -> list[str]:
                path = channel / name
                return path.read_text().split() if path.exists() else []

            world.until(lambda: len(commits("started")) == 2, "the step to be tried again")
            world.kill("coordinator")
            world.kill("machine-a")
            world.start()
            (channel / "open").touch()
            world.until(lambda: self._has_ended(world, "r-week"), "the batch to end")
            self.assertEqual(commits("published"), [world.main()])
            self.assertEqual(commits("started"), [world.main()] * 2)
            self.assertEqual(world.ask("status")["questions"], 0)

    @staticmethod
    def _has_ended(world: World, request: str) -> bool:
        return any(item["action"] == "move:main" for item in world.ask("why", request)["batches"])


if __name__ == "__main__":
    unittest.main()

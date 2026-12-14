"""A machine shared with a person: while they need one resource, only the work that wants it waits."""

import unittest

from tests.e2e.projects import LIBRARY, PYTHON, Json
from tests.e2e.world import World

ASK = "import sys; from pathlib import Path; sys.exit(0 if Path(sys.argv[1]).exists() else 1)"


class HoldTest(unittest.TestCase):
    def test_check_waits_for_the_owner_while_the_agent_builds(self) -> None:
        with World(LIBRARY) as world:
            playing = world.root / "owner-is-playing"
            playing.touch()
            machine = world.configuration["machines"]["machine-a"]
            machine["capacity"]["gpu"] = 1
            machine["hold"] = {"gpu": [*PYTHON, "-c", ASK, str(playing)]}
            world.configuration["gates"]["library-check"]["uses"] = {"gpu": 1}
            world.write_configuration()
            world.start()
            week: Json = {"write": {"week.py": "DAYS = 7\n"}}
            world.submit("r-week", "Add the length of a week", {"builder": [week]})
            world.reaches("r-week", "gate")
            said = world.until(
                lambda: next((line for line in self._status(world) if "on hold" in line), ""), "the reason"
            )
            self.assertIn("no new work for gpu: on hold: its owner uses it", said)
            self.assertEqual([job["kind"] for job in world.jobs("r-week")].count("run"), 0)
            playing.unlink()
            world.land("r-week")
            self.assertEqual(world.file_on_main("week.py"), "DAYS = 7")

    @staticmethod
    def _status(world: World) -> list[str]:
        return [line for line in world.astronous("status").splitlines() if line.startswith("machine-a")]


if __name__ == "__main__":
    unittest.main()

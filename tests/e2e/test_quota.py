"""Two accounts at work, one nearly spent: the factory reads both and chooses, and nobody tells it to."""

import json
import unittest

from tests.e2e.projects import LIBRARY, PYTHON, Json
from tests.e2e.world import World

PRINT = "import sys; from pathlib import Path; print(Path(sys.argv[1], 'limits.json').read_text())"
READING: Json = {
    "command": [*PYTHON, "-c", PRINT, "{account_home}"],
    "every": "1m",
    "windows": {"week": {"used": "weekly.used_percent", "resets": "weekly.resets_at"}},
}


class QuotaTest(unittest.TestCase):
    def test_work_goes_to_the_account_with_room_and_stops_at_its_ceiling(self) -> None:
        with World(LIBRARY, accounts=("account-a", "account-b")) as world:
            for name, used in (("account-a", 47), ("account-b", 15)):
                told = {"weekly": {"used_percent": used, "resets_at": 4_000_000_000}}
                (world.root / name / "limits.json").write_text(json.dumps(told))
                world.configuration["accounts"][name]["limits"]["week"] = "85%"
            world.configuration["adapters"]["scripted"]["quota_reading"] = READING
            world.write_configuration()
            world.start()
            world.until(lambda: "no quota reading" not in world.astronous("status"), "both readings")
            self.assertIn("week 15% of 85%", world.astronous("status"))
            for number in (1, 2):
                week: Json = {"write": {f"week_{number}.py": "DAYS = 7\n"}}
                world.submit(
                    f"r-{number}", f"Add week {number}", {"builder": [week]}, "--area", f"week_{number}.py"
                )
            world.land("r-1", "r-2")
            used = {job["account"] for name in ("r-1", "r-2") for job in world.jobs(name) if job["account"]}
            self.assertEqual(used, {"account-b"})


if __name__ == "__main__":
    unittest.main()

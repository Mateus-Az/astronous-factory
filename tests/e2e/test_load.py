"""Many requests at once, two machines and one killed coordinator: every one lands, and none is built twice."""

import unittest

from tests.e2e.projects import LIBRARY
from tests.e2e.world import World

REQUESTS = 16


class LoadTest(unittest.TestCase):
    def test_every_request_lands_once(self) -> None:
        names = [f"r-{number}" for number in range(REQUESTS)]
        with World(LIBRARY, machines=2) as world:
            world.start("machine-a", "machine-b")
            for number, name in enumerate(names):
                write = {"write": {f"week_{number}.py": f"DAYS = {7 * number}\n"}}
                world.submit(
                    name,
                    f"Add week {number}",
                    {"builder": [write]},
                    "--area",
                    f"week_{number}.py",
                    "--risk",
                    "low",
                )
            world.until(lambda: any(world.starts(name) for name in names), "the first builder to start")
            world.kill("coordinator")
            world.start_coordinator()
            world.land(*names)
            landed = world.git("ls-tree", "--name-only", "main").splitlines()
            self.assertEqual(sum(name.startswith("week_") for name in landed), REQUESTS)
            self.assertEqual({name: len(world.starts(name)) for name in names}, dict.fromkeys(names, 1))


if __name__ == "__main__":
    unittest.main()

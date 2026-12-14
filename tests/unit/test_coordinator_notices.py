"""What waits for a person leaves the running coordinator through the channel that person chose."""

import json
import sys
import time
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.coordinator import announcer
from astronous.coordinator.service import Coordinator
from tests.unit import test_coordinator_operator as operator
from tests.unit.test_coordinator_world import World, WorldTest, make_configuration

PEOPLE = {"approve_batch": ("ana",), "answer_request": ("bo",)}


def matters(world: World) -> list[tuple[str, str, str]]:
    with world.runtime.store.database.read() as connection:
        found = announcer.read_matters(connection, PEOPLE, world.runtime.store.clock())
    return [(matter.person, matter.project, matter.summary) for matter in found]


class AlertTest(operator.ConfiguredWorldTest):
    def test_an_alert_is_told_too(self) -> None:
        self.document["flows"]["quick"] = {"extends": "standard", "limits": {"reworks": 1}}
        self.document["projects"]["web-shop"]["flow"] = "quick"
        self.reload()
        self.world.run()
        ((person, _, summary),) = matters(self.world)
        self.assertEqual(person, "bo")
        self.assertIn("astronous activate quick", summary)


class RunningTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.folder / "home"
        (self.home / "config").mkdir(parents=True)

    def configure(self, channels: list[str]) -> None:
        self.inbox = self.folder / "inbox"
        program = f"import sys; open({str(self.inbox)!r}, 'a').write(sys.stdin.read() + '\\n')"
        settings = {
            "group_window_s": 0,
            "channels": {"inbox": {"type": "command", "argv": [sys.executable, "-c", program]}},
            "people": {"ana": {"channels": channels}},
            "default_person": "ana",
        }
        (self.home / "config" / "notices.yaml").write_text(json.dumps(settings))

    def test_the_coordinator_tells_a_question_once(self) -> None:
        self.configure(["inbox"])
        with (
            mock.patch.object(announcer, "EVERY_S", 0.02),
            Coordinator(make_configuration(self.folder), self.home) as coordinator,
        ):
            coordinator.runtime.store.change(
                lambda change: change.connection.execute(
                    "INSERT INTO questions VALUES ('q-1', 'answer_request', 'request/gone', '', 0, '', "
                    "'Which color?', '[]', '[]', ?, NULL, NULL, NULL)",
                    (time.time(),),
                )
            )
            deadline = time.monotonic() + 10
            while not self.inbox.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.2)
        (message,) = self.inbox.read_text().splitlines()
        self.assertIn("Which color?", message)

    def test_a_mistake_in_the_file_is_told_at_the_start(self) -> None:
        self.configure(["pager"])
        with self.assertRaisesRegex(ConfigError, "person ana"):
            Coordinator(make_configuration(self.folder), self.home).__enter__()

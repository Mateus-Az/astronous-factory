"""What finished requests left is looked for on a schedule, and removed only when the settings say so."""

import json
import os
from typing import Any

from astronous.coordinator.cleaner import Cleaner
from astronous.coordinator.rows import dump, store_fact
from astronous.coordinator.store import Change
from astronous.engine.facts import Fact
from tests.unit.test_coordinator_world import WorldTest, complete_stages


class CleanerTest(WorldTest):
    def prepare(self, **schedule: Any) -> Cleaner:
        """Leave a capture of a merged batch, one of an open batch and one of a folder nobody knows."""
        self.captures = self.folder / "captures"
        for name in ("b-1", "b-2", "unknown"):
            (self.captures / name).mkdir(parents=True)
            (self.captures / name / "shot.png").write_bytes(b"x" * 10)
            os.utime(self.captures / name / "shot.png", (1, 1))
        captures = {"roots": [str(self.captures)], "keep_merged_batches": 0}
        rules = {
            "state": {"stages": complete_stages()},
            "cleanup": {"captures": captures, "schedule": schedule},
        }
        world = self.make_world(rules=rules)
        world.runtime.store.change(self.add_batches)
        return Cleaner(world.runtime, self.folder / "home")

    def add_batches(self, change: Change) -> None:
        for number, stage in ((1, "main"), (2, "approval")):
            members = [{"id": f"request/r-{number}"}]
            change.connection.execute(
                "INSERT INTO subjects (id, kind, project, profile, stage, since, record, ended) "
                "VALUES (?, 'batch', 'web-shop', 'web-shop/batch', ?, 0, ?, ?)",
                (f"batch/b-{number}", stage, dump({"members": members}), stage == "main"),
            )
        store_fact(change.connection, "batch/b-1/git.merged", Fact(True, observed_at=change.now))

    def left(self) -> list[str]:
        return sorted(path.parent.name for path in self.captures.glob("*/shot.png"))

    def test_it_only_lists_until_it_is_told_to_remove(self) -> None:
        self.prepare().look()
        self.assertEqual(self.left(), ["b-1", "b-2", "unknown"])
        audit = json.loads((self.folder / "home" / "cleanup" / "audit.json").read_text())
        self.assertEqual({item["owner"]: item["verdict"] for item in audit["items"]}["b-1"], "safe")

    def test_it_removes_only_what_belongs_to_merged_work(self) -> None:
        self.prepare(apply=True).look()
        self.assertEqual(self.left(), ["b-2", "unknown"])

    def test_nothing_is_looked_for_without_settings(self) -> None:
        self.assertFalse(Cleaner(self.make_world().runtime, self.folder / "home").is_wanted)

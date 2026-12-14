"""A cause outside the factory becomes one request of the coordinator, and stops being one when it ends."""

import json
import logging
import time
from dataclasses import replace
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.coordinator import signal_reader
from astronous.coordinator.service import Coordinator
from astronous.coordinator.signal_reader import SignalReader
from tests.unit.test_coordinator_flow import observe_base, observe_merged
from tests.unit.test_coordinator_world import WorldTest, commit, make_configuration

FACT = {"project": "web-shop", "kind": "build_failure", "key": "main/unit", "title": "Build failed on main"}


class SignalTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(logging.disable, logging.NOTSET)
        logging.disable(logging.WARNING)
        self.home = self.folder / "home"
        self.source = self.folder / "facts.json"
        self.configure()

    def configure(self, **changes: Any) -> None:
        source = {"name": "builds", "type": "file", "path": str(self.source), "every_s": 1, **changes}
        (self.home / "config").mkdir(parents=True, exist_ok=True)
        (self.home / "config" / "signals.yaml").write_text(json.dumps({"sources": [source]}))

    def see(self, *facts: dict[str, Any]) -> None:
        self.source.write_text(json.dumps([{**fact, "time": self.world.now} for fact in facts]))
        SignalReader(self.world.runtime, self.home, lambda: self.world.now).read()
        self.world.run()
        self.world.now += 10

    def requests(self) -> list[tuple[str, str]]:
        rows = self.world.rows("SELECT id, stage FROM subjects WHERE kind = 'request' ORDER BY since, id")
        return [(row["id"], row["stage"]) for row in rows]


class ReaderTest(SignalTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def test_one_cause_is_one_request_until_it_is_gone(self) -> None:
        self.see(FACT)
        self.see(FACT)
        ((name, stage),) = self.requests()
        self.assertEqual(stage, "build")
        self.see({**FACT, "resolved": True})
        self.assertEqual(self.requests(), [(name, "cancelled")])

    def test_a_cause_that_returns_after_the_merge_is_a_regression(self) -> None:
        self.see(FACT)
        ((name, _),) = self.requests()
        observe_merged(self.worker, name, commit(1))
        self.see()
        self.see()
        self.see(FACT)
        titles = [
            row["record"] for row in self.world.rows("SELECT record FROM subjects WHERE kind = 'request'")
        ]
        self.assertEqual(len(titles), 2)
        self.assertTrue(any("Regression: Build failed" in title for title in titles))

    def test_signals_wait_while_the_queue_is_full_and_a_wrong_one_blocks_nobody(self) -> None:
        active = self.world.runtime.active
        factory = replace(active.configuration.factory, queued_requests=0)
        full = replace(active, configuration=replace(active.configuration, factory=factory))
        with mock.patch.object(self.world.runtime, "active", full):
            self.see(FACT, {**FACT, "project": "unknown"})
        self.assertEqual(self.requests(), [])
        self.see()
        self.assertEqual(len(self.requests()), 1)
        self.assertEqual(list((self.home / "signals" / "outbox").iterdir()), [])


class RunningTest(SignalTest):
    def test_the_coordinator_reads_the_sources_by_itself(self) -> None:
        self.source.write_text(json.dumps([FACT]))
        with Coordinator(make_configuration(self.folder), self.home) as coordinator:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with coordinator.runtime.store.database.read() as connection:
                    if connection.execute("SELECT 1 FROM subjects WHERE id LIKE 'request/sig-%'").fetchone():
                        return
                time.sleep(0.01)
        self.fail("the fact never became a request")

    def test_nothing_is_written_without_sources(self) -> None:
        (self.home / "config" / "signals.yaml").unlink()
        with (
            mock.patch.object(signal_reader, "EVERY_S", 0.01),
            Coordinator(make_configuration(self.folder), self.home),
        ):
            time.sleep(0.1)
        self.assertFalse((self.home / "signals").exists())

    def test_a_mistake_in_the_file_is_told_at_the_start(self) -> None:
        self.configure(every_s="often")
        with self.assertRaises(ConfigError):
            Coordinator(make_configuration(self.folder), self.home).__enter__()

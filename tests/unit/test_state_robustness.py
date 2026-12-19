"""Damage, neighbors and clocks that must not change what the state says, or stop the other requests."""

import json
import os
import subprocess
import sys
import unittest
from dataclasses import replace
from unittest import mock

from astronous.common.errors import StateError
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.executions import Failure
from astronous.engine.state.git import Repository
from astronous.engine.state.model import Branch, Execution, ExecutionStatus, from_record, to_record
from astronous.engine.state.queue import Situation
from astronous.engine.state.store import RequestStore
from astronous.engine.state.tracker import Tracker
from astronous.engine.state.transitions import Order
from tests.unit.test_state import NOW, RepositoryTestCase, TrackerTest, move, request_in, verdict


class MergeProofTest(RepositoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.branch("work")
        self.start = self.git("rev-parse", "main")
        self.tip = self.commit("work", "work.txt")
        self.commit("main", "other.txt")

    def merged(self) -> bool:
        return Repository(self.clone).prove("main", Branch("work", self.tip, self.start, self.tip)).merged

    def test_a_replacement_object_cannot_present_a_branch_as_merged(self) -> None:
        self.git("replace", "--graft", "main", "main^", "work")
        self.assertEqual(self.git("merge-base", "main", "work"), self.tip)
        self.assertFalse(self.merged())

    def test_a_git_variable_of_the_caller_does_not_answer_for_another_repository(self) -> None:
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.clone), str(other)], check=True)
        subprocess.run(
            ["git", "-C", str(other), "merge", "-q", "--no-ff", "-m", "m", "origin/work"],
            check=True,
            capture_output=True,
        )
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            self.assertFalse(self.merged())

    @unittest.skipIf(sys.platform == "win32", "reason: Windows filenames are always Unicode")
    def test_a_branch_name_that_is_not_utf8_does_not_stop_the_others(self) -> None:
        (self.clone / ".git" / "refs" / "heads" / os.fsdecode(b"caf\xe9")).write_text(f"{self.tip}\n")
        self.assertIn("work", Repository(self.clone).tips("main"))


class RecordTest(unittest.TestCase):
    def test_a_field_of_another_type_is_a_malformed_record(self) -> None:
        record = json.loads(json.dumps(to_record(request_in("build", executions={"a": Execution("a")}))))
        self.assertEqual(from_record(record).stage, "build")
        for change in ({"since": None}, {"round": "1"}, {"stage": 5}, {"reworks": True}):
            with self.subTest(change=change), self.assertRaises(StateError):
                from_record({**record, **change})
        with self.assertRaises(StateError):
            from_record({**record, "branch": {**record["branch"], "commit": None}})


class VerdictTest(unittest.TestCase):
    def test_a_verdict_of_another_shape_is_refused(self) -> None:
        for evidence in (verdict(verdict=["APPROVE"]), verdict(verdict={}), verdict(verdict=None)):
            with self.subTest(text=evidence.text), self.assertRaises(StateError):
                move(request_in("gate"), "review", evidence)
        with self.assertRaisesRegex(StateError, "not a JSON verdict"):
            move(request_in("gate"), "review", Evidence("v", NOW + 1, "[" * 200_000))


class CycleTest(TrackerTest):
    def test_a_stage_the_configuration_lost_stops_only_its_own_request(self) -> None:
        self.create("one")
        self.create("two")
        path = self.root / "requests" / "open" / "one.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "stage": "polish"}))
        for call in (self.tracker.reconcile, self.tracker.recover, self.tracker.queue):
            with self.subTest(call=call.__name__):
                self.assertEqual(["one"], [problem.id for problem in call()[1]])
        self.assertEqual(["two"], [item.id for item in self.tracker.queue()[0]])
        with self.assertRaisesRegex(StateError, "polish"):
            self.tracker.fail("one", Failure("builder"))

    def test_an_ended_request_left_among_the_open_by_a_crash_is_put_away(self) -> None:
        request = self.create("one")
        path = self.root / "requests" / "open" / "one.json"
        path.write_text(json.dumps(to_record(replace(request, stage="cancelled", reason="x"))))
        self.tracker.reconcile()
        self.assertFalse(path.exists())
        self.assertEqual(self.stage("one"), "cancelled")

    def test_one_request_that_cannot_be_recovered_does_not_stop_the_rest(self) -> None:
        for name in ("one", "two"):
            self.create(name)
            self.tracker.move(name, Order("build"))
            self.alive.add(name)
            self.tracker.start(name, Execution("builder", handle=name))
        self.alive.clear()
        update = self.tracker._update

        def fails_for_one(request_id: str, change: object) -> object:
            if request_id == "one":
                raise StateError("changed too often")
            return update(request_id, change)

        with mock.patch.object(self.tracker, "_update", fails_for_one):
            lost, problems = self.tracker.recover()
        self.assertEqual((["two"], ["one"]), ([item.id for item in lost], [item.id for item in problems]))

    def test_requests_closed_by_another_process_leave_the_memory(self) -> None:
        self.create("one")
        self.tracker.reconcile()
        other = Tracker(
            self.settings, RequestStore(self.root / "requests"), lambda: self.now, lambda _: False
        )
        other.move("one", Order("cancelled", "x"))
        self.tracker.reconcile()
        self.assertEqual({}, self.store._cache)

    def test_a_retry_does_not_wait_for_a_clock_that_was_set_back(self) -> None:
        self.create("one")
        self.tracker.move("one", Order("build"))
        self.tracker.fail("one", Failure("builder", "quota"))
        self.assertEqual(self.tracker.queue()[0][0].situation, Situation.RETRY_LATER)
        self.assertEqual(self.store.load("one").executions["builder"].status, ExecutionStatus.FAILED)
        self.now -= 30 * 86_400
        self.assertEqual(self.tracker.queue()[0][0].situation, Situation.READY)


if __name__ == "__main__":
    unittest.main()

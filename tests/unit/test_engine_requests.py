"""Moves of requests through the real request state, with a real Git repository where Git is what decides."""

import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from astronous.engine.actions import Action, ActionKind, OutcomeStatus
from astronous.engine.requests import Plan, RequestMover, to_subject
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.store import RequestStore
from astronous.engine.state.tracker import NewRequest, Tracker
from astronous.engine.state.transitions import Order
from tests.unit.engine_world import NOW, SETTINGS, World

COMMIT = "a" * 40


def move_action(entry: int, to: str, commit: str) -> Action:
    arguments = {"commit": commit, "facts": {}}
    return Action(
        "key", ActionKind.MOVE, "request/r-1", "R", entry, to=to, arguments=arguments, reason="because"
    )


class MoverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = World()
        self.addCleanup(self.world.connection.close)
        self.world.add_request("r-1")
        self.mover = self.world.request_mover()

    def test_repeated_move_happens_once(self) -> None:
        action = move_action(1, "build", "")
        self.assertIsNone(self.mover.find(action))
        outcomes = [self.mover.perform(action).status for _ in range(2)]
        self.assertEqual(outcomes, [OutcomeStatus.DONE, OutcomeStatus.DONE])
        self.assertEqual(len(self.world.requests["r-1"].history), 1)

    def test_move_decided_before_another_one_is_stale(self) -> None:
        self.world.move("r-1", Order("cancelled", "a person asked"))
        self.assertEqual(self.mover.perform(move_action(1, "build", "")).status, OutcomeStatus.STALE)

    def test_move_decided_about_an_older_commit_is_stale(self) -> None:
        self.world.commit_on("r-1", "b" * 40)
        self.assertEqual(self.mover.perform(move_action(1, "build", "a" * 40)).status, OutcomeStatus.STALE)
        self.assertEqual(self.world.requests["r-1"].stage, "queue")

    def test_move_decided_before_a_concurrent_one_is_stale(self) -> None:
        self.world.commit_on("r-1", COMMIT)
        self.world.requests["r-1"] = replace(self.world.requests["r-1"], stage="gate")
        facts = {"gate.result": {"value": "passed", "evidence": "request:r-1", "reason": ""}}
        action = replace(move_action(1, "batch", COMMIT), arguments={"commit": COMMIT, "facts": facts})

        def read(name: str) -> Evidence:
            evidence = self.world.read_evidence(name)
            self.world.move("r-1", Order("review", "review needed", (evidence,)))
            return evidence

        outcome = replace(self.mover, read_evidence=read).perform(action)
        self.assertEqual(outcome.status, OutcomeStatus.STALE)
        self.assertEqual(self.world.requests["r-1"].stage, "review")

    def test_move_the_state_refuses_fails_with_its_reason(self) -> None:
        outcome = self.mover.perform(move_action(1, "review", ""))
        self.assertEqual(outcome.status, OutcomeStatus.FAILED)
        self.assertIn("queue -> review is not allowed", outcome.reason)

    def test_moves_are_counted_since_the_last_decision_of_a_person(self) -> None:
        for stage in ("build", "escalated", "queue", "build"):
            self.world.move("r-1", Order(stage, "because"))
        subject = to_subject(self.world.requests["r-1"], Plan(), SETTINGS)
        self.assertEqual((subject.entry, subject.moves, subject.repository), (5, 1, "web-shop"))


class GitTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "repository"
        self.git("init", "-q", "-b", "main", str(self.path), path=Path(folder.name))
        self.commit("base")
        self.git("checkout", "-q", "-b", "work/r-1")
        store = RequestStore(Path(folder.name) / "state")
        self.tracker = Tracker(SETTINGS, store, lambda: NOW, lambda handle: False)
        self.tracker.create(NewRequest("r-1", repository=str(self.path), base_ref="main"))
        self.load = store.load
        world = World()
        self.addCleanup(world.connection.close)
        self.mover = RequestMover(SETTINGS, self.tracker, store.load, world.read_evidence, lambda: NOW)

    def git(self, *arguments: str, path: Path | None = None) -> str:
        identity = [
            "-c",
            "user.name=Agent",
            "-c",
            "user.email=agent@example.com",
            "-c",
            "commit.gpgsign=false",
        ]
        command = ["git", "-C", str(path or self.path), *identity, *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message: str) -> str:
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def test_new_commit_sends_a_request_in_a_batch_back_to_the_gate(self) -> None:
        self.assertEqual(self.mover.perform(move_action(1, "build", self.head())).status, OutcomeStatus.DONE)
        (self.path / "change.txt").write_text("change", encoding="utf-8")
        self.git("add", "change.txt")
        self.commit("change")
        self.tracker.reconcile()
        self.assertEqual(self.mover.perform(move_action(2, "gate", self.head())).status, OutcomeStatus.DONE)
        self.tracker.move("r-1", Order("escalated", "a question"))
        self.tracker.move("r-1", Order("batch", "accepted"))
        self.tracker.move("r-1", Order("tests"))
        seen = self.head()
        outcome = self.mover.perform(move_action(6, "gate", seen))
        self.assertEqual(outcome.status, OutcomeStatus.FAILED)
        self.assertIn("does not confirm", outcome.reason)
        self.commit("another change")
        self.assertEqual(self.mover.perform(move_action(6, "gate", seen)).status, OutcomeStatus.DONE)
        self.assertEqual(self.load("r-1").stage, "gate")

    def test_cancellation_does_not_wait_for_a_commit_nobody_recorded(self) -> None:
        seen = self.head()
        self.commit("still working")
        self.assertEqual(self.mover.perform(move_action(1, "cancelled", seen)).status, OutcomeStatus.DONE)

    def head(self) -> str:
        return self.load("r-1").branch.commit


if __name__ == "__main__":
    unittest.main()

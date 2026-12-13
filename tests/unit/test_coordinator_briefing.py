"""What an ordered agent is told besides its request: failed tries, the delivery it judges and its own last verdict."""

import sqlite3
import unittest
from types import SimpleNamespace
from typing import Any, cast

from astronous.coordinator.briefing import _evidence_of
from astronous.coordinator.rows import SubjectRow
from astronous.coordinator.schema import SCRIPT
from tests.unit.test_coordinator_flow import REJECTED, observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest, commit, complete_stages

DELIVERED = {
    "status": "delivered",
    "summary": "rounds once",
    "criteria_met": [{"criterion": "it works", "evidence": "test_total passes"}],
    "questions": [],
}


class BriefingWorld(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)
        self.world.request("cart")

    def next_job(self) -> dict[str, Any]:
        return only_job(self, self.world, self.worker)

    def given(self, job: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = job["spec"]["input"]
        return found

    def build_and_pass_the_gate(self, number: int) -> None:
        self.worker.finish(self.next_job(), commit=commit(number), output=DELIVERED)
        self.worker.finish(self.next_job())


class BriefingTest(BriefingWorld):
    def test_the_first_agent_is_told_nothing_more(self) -> None:
        self.assertFalse({"attempts", "delivery", "reviewed"} & self.given(self.next_job()).keys())

    def test_the_next_try_is_told_how_the_last_one_ended(self) -> None:
        self.worker.finish(self.next_job(), "invalid_output", output={"reason": "committed nothing"})
        self.world.now += 3600
        self.worker = self.world.join()
        (attempt,) = self.given(self.next_job())["attempts"]
        self.assertEqual((attempt["outcome"], attempt["reason"]), ("invalid_output", "committed nothing"))

    def test_a_failure_of_the_machine_is_not_told(self) -> None:
        self.worker.finish(self.next_job(), "launch", output={"reason": "the disk is full"})
        self.world.now += 3600
        self.worker = self.world.join()
        self.assertNotIn("attempts", self.given(self.next_job()))

    def test_a_reviewer_reads_what_the_builder_claims(self) -> None:
        self.build_and_pass_the_gate(1)
        delivery = self.given(self.next_job())["delivery"]
        self.assertIn("rounds once", delivery)
        self.assertIn("criterion: it works; evidence: test_total passes", delivery)

    def test_a_second_review_starts_from_the_first_one(self) -> None:
        self.build_and_pass_the_gate(1)
        self.worker.finish(self.next_job(), output=REJECTED)
        self.build_and_pass_the_gate(2)
        given = self.given(self.next_job())
        self.assertEqual(given["reviewed"], commit(1))
        self.assertIn("the total is wrong", given["findings"][0]["reason"])

    def test_a_red_gate_after_a_review_does_not_replace_the_findings_of_the_reviewer(self) -> None:
        self.build_and_pass_the_gate(1)
        self.worker.finish(self.next_job(), output=REJECTED)
        self.worker.finish(self.next_job(), commit=commit(2), output=DELIVERED)
        self.worker.finish(self.next_job(), "exit", output={"reason": "test_total is red"})
        self.assertIn("test_total is red", str(self.given(builder := self.next_job())["findings"]))
        self.worker.finish(builder, commit=commit(3), output=DELIVERED)
        self.worker.finish(self.next_job())
        self.assertIn("the total is wrong", str(self.given(self.next_job())["findings"]))


CONTEST = {"finding": "the total is wrong", "proof": "test_total passes"}


class ContestTest(BriefingWorld):
    def contest(self) -> dict[str, Any]:
        """Send the work back once, answer with a contest and return the job of the next review."""
        self.build_and_pass_the_gate(1)
        self.worker.finish(self.next_job(), output=REJECTED)
        self.worker.finish(self.next_job(), commit=commit(2), output={**DELIVERED, "contested": [CONTEST]})
        self.worker.finish(self.next_job())
        return self.next_job()

    def test_a_contest_reaches_the_next_review_until_that_role_answers(self) -> None:
        review = self.contest()
        self.assertEqual(self.given(review)["contested"], [CONTEST])
        self.worker.finish(review, "invalid_output", output={"reason": "no answer to the contest"})
        self.world.now += 300
        self.worker = self.world.join()
        self.assertEqual(self.given(self.next_job())["contested"], [CONTEST])

    def test_a_refused_contest_goes_back_with_its_reason(self) -> None:
        answers = [{"number": 1, "accepted": False, "reason": "the test misses tax"}]
        self.worker.finish(self.contest(), output={**REJECTED, "contested_answers": answers})
        builder = self.given(self.next_job())
        self.assertIn("contest refused: the test misses tax", str(builder["findings"]))
        self.assertNotIn("contested", builder)


class EvidenceOfTest(unittest.TestCase):
    def test_a_job_without_a_specification_does_not_hide_the_evidence(self) -> None:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.executescript(SCRIPT)
        spec = '{"workspace": {"start_commit": "c1"}}'
        for key, shown in (("asked", ""), ("shot", spec)):  # an answered question leaves a job with no spec
            connection.execute(
                "INSERT INTO jobs (key, subject, kind, slot, entry, basis, number, status, spec, created_at) "
                "VALUES (?, 'r', 'k', 's', 0, '', 0, 'finished', ?, 0)",
                (key, shown),
            )
        connection.execute("INSERT INTO evidence VALUES ('shot', 'page', 'wide', 'abc', 1, 'image/png')")
        subject = cast(SubjectRow, SimpleNamespace(id="r", commit="c1"))
        self.assertEqual(_evidence_of(connection, subject)["evidence"][0]["sha256"], "abc")


class PackSettingsTest(WorldTest):
    def test_settings_of_the_pack_travel_to_the_worker(self) -> None:
        rules = {"state": {"stages": complete_stages()}, "context_pack": {"budget_bytes": 2000}}
        joined = self.make_world(rules=rules).join().joined
        self.assertEqual(joined["settings"]["context_pack"], {"budget_bytes": 2000})


if __name__ == "__main__":
    unittest.main()

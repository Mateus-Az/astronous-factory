"""The rules of a person on the path that runs: in the prompt of an agent, and as a check that blocks at the gate."""

import sys

from astronous.adapters import Cause
from astronous.worker.model import Outcome
from tests.unit import test_worker_jobs as jobs


class OwnerRulesTest(jobs.JobCase):
    identity, answer, add, build = (
        jobs.AgentJobTest.identity,
        jobs.AgentJobTest.answer,
        jobs.AgentJobTest.add,
        jobs.AgentJobTest.build,
    )

    def write_rule(self, name: str, text: str) -> None:
        path = self.root / "home" / "rulebook" / "rules" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def gate(self, text: str) -> Outcome:
        commit = self.commit("work", {"b.txt": text}, self.base)
        step = {"name": "ok", "command": [sys.executable, "-c", ""]}
        workspace = {"start_commit": commit, "expected_base": self.base}
        return self.perform("command", job="gate", steps=[step], workspace=workspace)

    def test_a_builder_reads_the_rules_of_its_work_as_orders(self) -> None:
        self.write_rule("totals", "Round once, at the end.")
        self.write_rule("pages", "---\nproject: another-shop\n---\nUse the blue button.")
        self.build(f"cat >prompt; {self.add('b.txt')}{self.answer(jobs.READY)}")
        (prompt,) = self.root.glob("work/*/tree/prompt")
        self.assertIn("Round once, at the end.", prompt.read_text())
        self.assertNotIn("blue button", prompt.read_text())

    def test_a_rule_that_blocks_fails_the_gate_with_its_text_and_line(self) -> None:
        self.write_rule("no-debug", "---\nforbid: debug\nstate: active\n---\nNo debug calls.")
        self.assertIs(self.gate("fine\n").cause, Cause.OK)
        blocked = self.gate("fine\ndebug\n")
        self.assertEqual((blocked.cause, blocked.finished), (Cause.EXIT, True))
        self.assertIn("b.txt:2", blocked.output["reason"])
        self.assertIn("No debug calls.", blocked.output["reason"])

    def test_a_rule_without_an_answer_is_not_a_failure_of_the_work(self) -> None:
        self.write_rule("lint", "---\ncommand: [make, lint]\nstate: active\n---\nLint.")
        outcome = self.gate("fine\n")
        self.assertEqual((outcome.cause, outcome.finished), (Cause.INVALID_OUTPUT, False))
        self.assertIn("rule lint gave no answer", outcome.output["reason"])

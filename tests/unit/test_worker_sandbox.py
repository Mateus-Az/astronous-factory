"""Jobs of a machine with `sandbox`: what they run is really enclosed, and the result says how well."""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

import astronous
from astronous.adapters import AdapterDefinition, Cause, parse_definition
from astronous.safety.sandbox.cli import main as sandbox_command
from astronous.worker.model import Outcome
from tests.unit import test_worker_copies as copies
from tests.unit import test_worker_jobs as jobs
from tests.unit import test_worker_proof as proofs


def isolates() -> bool:
    with contextlib.redirect_stdout(io.StringIO()):
        return sandbox_command(["status"]) == 0


def inline_agent(_case: jobs.JobCase, script: str) -> AdapterDefinition:
    """An agent whose program is in its command, because a file outside its tree does not exist for it."""
    return parse_definition("agent", {"start": ["sh", "-c", script]})


class SandboxCase(jobs.JobCase):
    def gate(self, *scripts: str) -> Outcome:
        steps = [{"name": f"s{n}", "command": ["sh", "-c", text]} for n, text in enumerate(scripts)]
        return self.perform("command", job="gate", steps=steps, workspace={"expected_base": self.base})


class HonestLevelTest(SandboxCase):
    def test_a_job_without_a_sandbox_says_so(self) -> None:
        self.assertEqual(self.gate("true").output["sandbox"], {"level": "none"})


class RefusedTest(SandboxCase):
    sandbox = "strict"

    def test_a_sandbox_that_starts_nothing_is_not_a_failure_of_the_work(self) -> None:
        config = self.root / "home" / "config" / "sandbox.yaml"
        config.parent.mkdir(parents=True)
        config.write_text("backends: [plain]\n")
        outcome = self.gate("true")
        self.assertEqual((outcome.cause, outcome.finished), (Cause.LAUNCH, False), outcome.output)
        self.assertIn("astronous sandbox status", outcome.output["reason"])


@unittest.skipUnless(isolates(), "this machine cannot isolate")
class IsolatedTest(SandboxCase):
    sandbox = "isolated"
    agent = inline_agent

    def setUp(self) -> None:
        super().setUp()
        self.secret = self.root / "secret"
        self.secret.write_text("not for a job")

    def test_a_check_sees_its_tree_and_nothing_else(self) -> None:
        passed = self.gate("cat a.txt", "git log -1 --format=%s")
        self.assertIs(passed.cause, Cause.OK, passed.output)
        self.assertEqual([step["text"].strip() for step in passed.output["steps"]], ["a", "change main"])
        self.assertIn(passed.output["sandbox"]["level"], ("isolated", "strict"))
        blocked = self.gate(f"cat {self.secret}")
        self.assertEqual((blocked.cause, blocked.finished), (Cause.EXIT, True), blocked.output)

    def test_a_program_the_sandbox_does_not_have_is_a_fault_of_the_machine(self) -> None:
        step = {"name": "lint", "command": ["program-nobody-has"]}
        outcome = self.perform("command", job="gate", steps=[step])
        self.assertIs(outcome.cause, Cause.LAUNCH, outcome.output)
        self.assertIn("toolchain", outcome.output["reason"])

    def test_a_builder_delivers_from_inside_and_reads_nothing_outside(self) -> None:
        repository = self.tools.repositories.get(str(self.remote))
        repository.fetch()
        jobs.git(repository.path, "config", "user.name", "a")
        jobs.git(repository.path, "config", "user.email", "a@localhost")
        script = f"""
            cat {self.secret} >stolen 2>/dev/null
            echo b >b.txt; git add b.txt stolen; git commit -qm work || exit 9
            PYTHONPATH={Path(astronous.__path__[0]).parent} {sys.executable} -P -m astronous.knowledge.messaging --root "$ASTRONOUS_MESSAGES" read agent --quiet || exit 8
            printf %s '{json.dumps(jobs.READY)}' >"$ASTRONOUS_OUTPUT"
        """
        outcome = self.build(script)
        self.assertTrue(outcome.finished, outcome)
        self.assertEqual(jobs.git(self.remote, "show", f"{outcome.commit}:stolen"), "")
        self.assertIn(outcome.output["sandbox"]["level"], ("isolated", "strict"))

    def test_a_builder_that_plants_a_git_setting_is_refused(self) -> None:
        script = "git init -q nested; mkdir -p .git/worktrees; echo x >.git/config.worktree; "
        outcome = self.build(f"{script}printf %s '{json.dumps(jobs.READY)}' >\"$ASTRONOUS_OUTPUT\"")
        self.assertIs(outcome.cause, Cause.INVALID_OUTPUT)
        self.assertIn("protected paths", outcome.output["reason"])
        self.assertEqual(self.tip("astronous/"), "")

    def build(self, script: str) -> Outcome:
        return self.perform(
            "agent",
            script,
            adapter="agent",
            role="builder",
            access="write",
            input={"title": "Add b", "done_when": "b exists", "round": 1},
            workspace={"branch": "astronous/r-1"},
        )


@unittest.skipUnless(isolates(), "this machine cannot isolate")
class IsolatedCopyTest(copies.PooledCase):
    sandbox = "isolated"
    agent = inline_agent

    def test_a_copy_of_the_pool_works_inside_with_its_own_temporary_folder(self) -> None:
        script = 'git log -1 --format=%s && cat a.txt && echo x >"$TMPDIR/x" && echo y >output'
        steps = [{"name": "ok", "command": ["sh", "-c", script]}]
        outcome = self.perform("command", job="gate", steps=steps, workspace={"expected_base": self.base})
        self.assertIs(outcome.cause, Cause.OK, outcome.output)
        self.assertIn(outcome.output["sandbox"]["level"], ("isolated", "strict"))


@unittest.skipUnless(isolates(), "this machine cannot isolate")
class IsolatedProofTest(proofs.SettleReviewTest):
    """The command of a reviewer is checked in the same sandbox, with the same answers."""

    sandbox = "isolated"
    agent = inline_agent


if __name__ == "__main__":
    unittest.main()

"""The findings of a reviewer on the path that runs: with `settle_reviews`, only what is proven sends work back."""

import json
import os
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.adapters import Cause
from astronous.execution.workspaces import NoRoomError
from astronous.quality.findings import Settler, build_settings
from astronous.worker.model import Outcome
from tests.unit import test_worker_jobs as jobs

FILE = "def is_weekend(day):\n    return day > 5\n"
_PYTHON = Path(sys.executable).as_posix() if sys.platform == "win32" else "python3"


def finding(**changes: Any) -> dict[str, Any]:
    return {
        "severity": "high",
        "reach": "default",
        "axis": "criterion",
        "file": "week.py",
        "line": 2,
        "problem": "Saturday is not a weekend day",
        "fix": "compare with 4",
        "anchor_kind": "reproduction",
        "anchor": f"{_PYTHON} -c 'import week; assert week.is_weekend(5)'",
        **changes,
    }


class SettleReviewTest(jobs.JobCase):
    def setUp(self) -> None:
        super().setUp()
        self.use({"settle_reviews": True})

    def use(self, settings: dict[str, Any]) -> None:
        environ = {"ASTRONOUS_HOME": str(self.root / "home"), "PATH": os.environ["PATH"]}
        self.tools = replace(self.tools, settler=Settler(build_settings(settings), jobs.ROLES, environ))

    def review(self, *findings: dict[str, Any]) -> Outcome:
        tip = self.commit("work", {"week.py": FILE}, self.base)
        verdict = {"verdict": "CHANGES", "summary": "wrong", "reviewed_sha": tip, "findings": list(findings)}
        return self.perform(
            "agent",
            f'printf %s {shlex.quote(json.dumps(verdict))} >"$ASTRONOUS_OUTPUT"',
            adapter="agent",
            role="code",
            access="read",
            provider="provider-a",
            input={"title": "Weekend", "done_when": "Saturday and Sunday are weekend days"},
            workspace={"start_commit": tip, "expected_base": self.base},
        )

    def test_a_proven_finding_goes_back_and_an_invented_one_does_not(self) -> None:
        invented = finding(
            line=1,
            problem="it opens a socket",
            anchor_kind="rule",
            anchor="week.py: socket.create_connection(",
        )
        outcome = self.review(finding(), invented)
        self.assertIs(outcome.cause, Cause.OK, outcome.output)
        self.assertEqual(outcome.output["verdict"], "changes")
        (kept,) = outcome.output["findings"]
        self.assertEqual(kept["problem"], "Saturday is not a weekend day")

    def test_changes_asked_without_any_proof_do_not_send_work_back(self) -> None:
        wrong = finding(anchor=f"{_PYTHON} -c 'import week; assert week.is_weekend(6)'")
        outcome = self.review(wrong)
        self.assertEqual((outcome.output["verdict"], outcome.output["findings"]), ("approve", []))
        self.use({})
        self.assertEqual(self.review(wrong).output["verdict"], "changes")

    def test_a_proof_nobody_can_run_is_a_question_with_its_reason(self) -> None:
        outcome = self.review(finding(anchor="program-nobody-has --check week.py"))
        self.assertEqual(outcome.output["verdict"], "unsure")
        self.assertIn("gave no answer", outcome.output["findings"][0])

    def test_a_machine_that_cannot_check_does_not_judge_the_work(self) -> None:
        (self.root / "home").mkdir()
        (self.root / "home" / "findings").write_text("in the way")
        outcome = self.review(finding())
        self.assertEqual((outcome.cause, outcome.finished), (Cause.LAUNCH, False))
        self.assertIsNone(outcome.not_before_s)

    def test_no_room_to_check_the_findings_asks_to_wait(self) -> None:
        with mock.patch("astronous.worker.agent_jobs.settle_review", side_effect=NoRoomError("full")):
            outcome = self.review(finding())
        self.assertEqual((outcome.cause, bool(outcome.not_before_s)), (Cause.LAUNCH, True))

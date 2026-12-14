"""Hardening tests for guard edge cases: push flags, write targets, remote removals, and insistence bounds."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.safety.guard import Decision, Event, Guard, Scope, build_policy, evaluate
from astronous.safety.guard.insistence import count_recent
from astronous.safety.guard.policy import Policy

POLICY = build_policy(
    {
        "protected_worktrees": ["frozen-*"],
        "forbidden_locks": ["/tmp/gpu-*"],
    }
)
SCOPE = Scope(
    worktree="/work/tree", delivery="/work/out", allowed_branch="work/job-1", temporary=("/tmp/job-1",)
)
HOME = "/people/agent"


def identity(path: str) -> str:
    return path


def judge(command: str, policy: Policy = POLICY, **fields: Any) -> Decision:
    fields.setdefault("scope", SCOPE)
    event = Event(
        action="command", command=command, current_dir="/work/tree", environment={"HOME": HOME}, **fields
    )
    return evaluate(event, policy, identity)


class GuardHardeningTest(unittest.TestCase):
    def assert_denied(self, decision: Decision, rule: str) -> None:
        self.assertFalse(decision.allowed, "expected a denial")
        assert decision.violation is not None
        self.assertEqual(decision.violation.rule, rule)

    def test_writing_variable_path_inside_worktree_is_allowed(self) -> None:
        self.assertTrue(judge('echo hi > "/work/tree/$OUT"').allowed)

    def test_pkill_with_end_of_options_separator_is_not_mistaken_for_full_match(self) -> None:
        self.assertTrue(judge("pkill -- build").allowed)

    def test_git_push_after_double_dash_still_checks_protected_branch(self) -> None:
        self.assert_denied(judge("git push origin -- -x:main", current_branch="work/job-1"), "git")

    def test_git_push_with_push_option_value_still_blocks_protected_current_branch(self) -> None:
        self.assert_denied(judge("git push -o ci.skip origin", current_branch="main"), "git")

    def test_git_push_with_non_force_flags_to_another_branch_is_allowed(self) -> None:
        for command in (
            "git push -u origin other-branch",
            "git push -ofast origin other-branch",
            "git push --verbose origin other-branch",
            "git push --p origin other-branch",
        ):
            with self.subTest(command=command):
                self.assertTrue(judge(command, current_branch="other-branch").allowed)

    def test_copy_onto_protected_file_is_denied_and_copy_with_dash_d_from_outside_is_allowed(self) -> None:
        self.assert_denied(judge("cp /work/tree/draft.md /work/tree/AGENTS.md"), "write")
        self.assertTrue(judge("cp -d /etc/hosts /work/tree/hosts.copy").allowed)

    def test_remote_removal_over_ssh_is_not_blocked_by_local_scope(self) -> None:
        self.assertTrue(judge("ssh machine-a 'rm -rf /tmp/remote-job'").allowed)

    def test_unset_clears_previous_directory_variable_value(self) -> None:
        self.assertTrue(judge('D=/etc; unset D; rm -rf "$D/out"').allowed)

    def test_nested_shells_deeper_than_limit_stop_recursing(self) -> None:
        command = "pkill -f x"
        for _ in range(11):
            escaped = command.replace("'", "'\\''")
            command = f"sh -c '{escaped}'"
        self.assertTrue(judge(command).allowed)

    def test_insistence_includes_denial_at_exact_window_boundary(self) -> None:
        records = [{"ts": 1000, "task": "job-1", "rule": "git", "simulated": False}]
        counts = count_recent(records, window_seconds=60, now=1060)
        self.assertEqual(1, counts[("job-1", "git")])

    def test_insistence_stays_false_when_denial_logging_is_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            environ = {"ASTRONOUS_HOME": str(home)}
            logging_guard = Guard(environ=environ, clock=lambda: 1000.0, resolve_real=identity, policy=POLICY)
            event = {
                "action": "command",
                "command": "pkill -f x",
                "task": "job-1",
                "current_dir": "/work/tree",
                "environment": {"HOME": HOME},
            }
            for _ in range(3):
                logging_guard.check(event)
            quiet_policy = build_policy({"log_denials": False})
            quiet_guard = Guard(
                environ=environ, clock=lambda: 1005.0, resolve_real=identity, policy=quiet_policy
            )
            decision = quiet_guard.check(event)
            self.assertFalse(decision.allowed)
            self.assertFalse(decision.insistent)


if __name__ == "__main__":
    unittest.main()

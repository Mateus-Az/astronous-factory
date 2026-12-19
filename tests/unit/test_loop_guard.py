"""Behavior of the loop guard: what it calls a loop, and what it leaves alone."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.errors import AdapterError, ConfigError
from astronous.safety.loop_guard import Action, Event, Kind, LoopGuard, StateStore, Verdict, load_config
from astronous.safety.loop_guard.cli import main
from astronous.safety.loop_guard.config import Config
from astronous.safety.loop_guard.errors import EventError
from astronous.safety.loop_guard.memory import Memory
from astronous.safety.loop_guard.rules import Observation, evaluate
from astronous.safety.loop_guard.signature import error_signature, normalize
from astronous.safety.loop_guard.steps import make_step
from astronous.safety.loop_guard.worktree import fingerprint

TASK = "web-shop"
FAILING = "error: undefined reference to `price_total`"


class GuardTestCase(unittest.TestCase):
    """A guard over a temporary directory, a controllable clock and a controllable worktree fingerprint."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = time.time()
        self.fingerprint_value = "fingerprint-1"
        self.config = load_config()
        self.build_guard(self.config)

    def build_guard(self, config: Config) -> None:
        self.config = config
        self.store = StateStore(self.root / "state", lambda: self.now)
        self.guard = LoopGuard(
            self.store, config, lambda: self.now, lambda path, files: self.fingerprint_value
        )

    def event(self, tool: str = "bash", command: str = "make test", **fields: Any) -> Event:
        fields.setdefault("session", "session-1")
        arguments = {"command": command} if tool == "bash" else {"path": command}
        return Event(task=TASK, tool=tool, arguments=arguments, **fields)

    def step(self, tool: str = "bash", command: str = "make test", gap: float = 10, **fields: Any) -> None:
        """Record one finished call and let `gap` seconds pass."""
        self.guard.record(self.event(tool, command, **fields))
        self.now += gap

    def fail_with_different_commands(self, count: int, start: int = 0) -> None:
        for number in range(start, start + count):
            self.step(command=f"make -j{number + 1}", result=FAILING, exit_code=2)

    def check(self, **fields: Any) -> Verdict:
        return self.guard.check(self.event(command="", **fields), self.root)

    def precheck(self, tool: str = "bash", command: str = "make test", **fields: Any) -> Verdict:
        return self.guard.precheck(self.event(tool, command, **fields))


class SameCallTest(GuardTestCase):
    def test_same_failing_call_with_only_time_and_pid_changing_is_blocked(self) -> None:
        for number, seconds in enumerate(("0.41s", "0.45s", "0.38s")):
            output = f"FAILED test_total at 10:0{number}:11 pid {4000 + number} after {seconds}"
            self.step(result=output, exit_code=1)
        verdict = self.precheck()
        self.assertEqual((verdict.action, verdict.kind), (Action.BLOCK, Kind.SAME_CALL))
        self.assertEqual(verdict.repetitions, 3)
        self.assertEqual(verdict.guidance, self.config.guidance["same_call"])

    def test_same_call_with_a_falling_failure_count_is_progress(self) -> None:
        for failures in ("3 failures", "2 failures", "1 failure"):
            self.step(command="ctest", result=failures, exit_code=1)
        self.assertEqual(self.precheck(command="ctest").action, Action.FOLLOW)
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_a_call_that_was_not_repeated_is_never_blocked(self) -> None:
        for _ in range(3):
            self.step(result="same output")
        self.assertEqual(self.precheck(command="make lint").action, Action.FOLLOW)

    def test_reading_the_same_file_twice_allows_a_third_read_no_longer(self) -> None:
        self.step("read", "notes.txt", result="same text")
        self.assertEqual(self.precheck("read", "notes.txt").action, Action.FOLLOW)
        self.step("read", "notes.txt", result="same text")
        self.assertEqual(self.precheck("read", "notes.txt").action, Action.BLOCK)

    def test_repeating_without_blocking_warns_then_interrupts(self) -> None:
        for _ in range(3):
            self.step(result="12 passed")
        self.assertEqual(self.check().action, Action.WARN)
        for _ in range(2):
            self.step(result="12 passed")
        self.assertEqual(self.check().action, Action.INTERRUPT)

    def test_an_edit_between_repetitions_is_verification_not_a_loop(self) -> None:
        for _ in range(4):
            self.step(result="12 passed")
            self.step("edit", "price.py", result="ok")
        self.step(result="12 passed")
        self.assertEqual(self.check().action, Action.FOLLOW)
        self.assertEqual(self.precheck().action, Action.FOLLOW)

    def test_an_edit_in_powershell_counts_as_an_edit(self) -> None:
        for number in range(4):
            self.step(result="12 passed")
            change = {"command": f"Set-Content price.py 'a = {number}'"}
            self.guard.record(replace(self.event(result="ok"), tool="powershell", arguments=change))
            self.now += 10
        self.step(result="12 passed")
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_the_same_sequence_without_edits_is_a_loop(self) -> None:
        for _ in range(4):
            self.step(result="12 passed")
        self.assertEqual(self.check().kind, Kind.SAME_CALL)

    def test_a_repetition_followed_by_an_edit_is_no_longer_a_loop(self) -> None:
        for _ in range(3):
            self.step(result="12 passed")
        self.step("edit", "price.py", result="ok")
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_a_waiting_flag_on_the_event_raises_the_repetition_limit(self) -> None:
        for _ in range(8):
            self.step(command="make remote", result="still running", waiting=True)
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_repeated_edits_are_not_a_loop(self) -> None:
        for _ in range(6):
            self.step("edit", "price.py", result="ok")
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_waiting_for_a_queue_tolerates_many_more_repetitions_and_never_interrupts(self) -> None:
        for _ in range(8):
            self.step(command="queue status", result="3 jobs queued")
        self.assertEqual(self.check().action, Action.FOLLOW)
        self.step(command="queue status", result="3 jobs queued")
        self.assertEqual(self.check().action, Action.WARN)
        for _ in range(6):
            self.step(command="queue status", result="3 jobs queued")
        self.assertEqual(self.check().action, Action.WARN)

    def test_waiting_by_command_or_by_output_alone_is_not_treated_as_a_loop(self) -> None:
        for _ in range(5):
            self.step(command="sleep 5", result="done", session="wait-cmd")
        self.assertEqual(self.check(session="wait-cmd").action, Action.FOLLOW)
        for _ in range(5):
            self.step(command="make remote", result="3 jobs queued", session="wait-out")
        self.assertEqual(self.check(session="wait-out").action, Action.FOLLOW)

    def test_agents_of_the_same_session_keep_separate_histories(self) -> None:
        for _ in range(3):
            self.step(result="same output", agent="builder")
        self.assertEqual(self.precheck(agent="builder").action, Action.BLOCK)
        self.assertEqual(self.precheck(agent="reviewer").action, Action.FOLLOW)

    def test_the_same_verdict_is_flagged_as_new_only_once(self) -> None:
        for _ in range(3):
            self.step(result="same output")
        first, second = self.check(), self.check()
        self.assertEqual((first.changed, second.changed), (True, False))


class SameErrorTest(GuardTestCase):
    def test_reworded_commands_with_one_error_warn_then_interrupt_then_escalate(self) -> None:
        self.fail_with_different_commands(3)
        warning = self.check()
        self.assertEqual(
            (warning.action, warning.kind, warning.repetitions), (Action.WARN, Kind.SAME_ERROR, 3)
        )
        self.fail_with_different_commands(2, start=3)
        self.assertEqual(self.check().action, Action.INTERRUPT)
        self.fail_with_different_commands(1, start=5)
        self.assertEqual(self.check().action, Action.ESCALATE)

    def test_a_step_that_succeeds_ends_the_run_of_errors(self) -> None:
        self.fail_with_different_commands(2)
        self.step(command="make lint", result="clean")
        self.fail_with_different_commands(2, start=2)
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_a_different_error_ends_the_run_of_errors(self) -> None:
        self.fail_with_different_commands(2)
        self.step(command="make other", result="error: no such file", exit_code=2)
        self.fail_with_different_commands(1, start=2)
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_edits_and_reads_between_failures_do_not_end_the_run(self) -> None:
        for number in range(3):
            self.step(command=f"make -j{number + 1}", result=FAILING, exit_code=2)
            self.step("edit", "price.py", result="ok")
            self.step("read", "price.py", result="source")
        self.assertEqual(self.check().kind, Kind.SAME_ERROR)

    def test_waiting_steps_do_not_end_the_run_of_errors(self) -> None:
        self.fail_with_different_commands(2)
        self.step(command="queue status", result="1 job queued")
        self.fail_with_different_commands(1, start=2)
        self.assertEqual(self.check().kind, Kind.SAME_ERROR)

    def test_a_step_that_succeeds_resets_the_interrupt_memory(self) -> None:
        self.fail_with_different_commands(5)
        self.assertEqual(self.check().action, Action.INTERRUPT)
        self.step(command="make lint", result="clean")
        self.assertEqual(self.check().action, Action.FOLLOW)
        self.fail_with_different_commands(7, start=5)
        self.assertEqual(self.check().action, Action.INTERRUPT)

    def test_a_clean_summary_is_not_mistaken_for_an_error(self) -> None:
        self.assertEqual(
            error_signature("0 errors in lint\nerror: boom", self.config),
            error_signature("error: boom", self.config),
        )
        self.assertEqual(
            error_signature("noise\nerror: boom at 10:11:12\nmore", self.config),
            error_signature("error: boom at 11:12:13", self.config),
        )

    def test_an_exit_code_without_output_still_counts_as_an_error(self) -> None:
        for number in range(3):
            self.step(command=f"make -j{number + 1}", exit_code=2)
        self.assertEqual(self.check().kind, Kind.SAME_ERROR)

    def test_checking_again_without_another_failure_does_not_escalate_early(self) -> None:
        self.fail_with_different_commands(5)
        self.assertEqual(self.check().action, Action.INTERRUPT)
        self.assertEqual(self.check().action, Action.INTERRUPT)

    def test_explicit_tool_error_without_exit_code_counts_as_same_error(self) -> None:
        for number in range(3):
            self.step("search", f"query-{number}", error="connection refused")
        verdict = self.check()
        self.assertEqual((verdict.action, verdict.kind), (Action.WARN, Kind.SAME_ERROR))


class ResumptionTest(GuardTestCase):
    def run_that_ends_in_the_same_error(self, session: str) -> Verdict:
        for number in range(3):
            self.step(command=f"make -j{number + 1}", result=FAILING, exit_code=2, session=session)
        return self.check(session=session)

    def test_the_same_error_surviving_three_resumptions_halts(self) -> None:
        first = self.run_that_ends_in_the_same_error("session-1")
        second = self.run_that_ends_in_the_same_error("session-2")
        third = self.run_that_ends_in_the_same_error("session-3")
        self.assertEqual([first.action, second.action, third.action], [Action.WARN, Action.WARN, Action.HALT])
        self.assertEqual(third.guidance, self.config.guidance["halt"])

    def test_checking_again_in_the_same_run_does_not_count_a_new_resumption(self) -> None:
        self.run_that_ends_in_the_same_error("session-1")
        self.run_that_ends_in_the_same_error("session-2")
        for _ in range(4):
            self.assertEqual(self.check(session="session-2").action, Action.WARN)

    def test_a_different_error_starts_the_count_again(self) -> None:
        self.run_that_ends_in_the_same_error("session-1")
        self.run_that_ends_in_the_same_error("session-2")
        for number in range(3):
            self.step(
                command=f"make -j{number + 9}", result="error: no such file", exit_code=2, session="session-3"
            )
        self.assertEqual(self.check(session="session-3").action, Action.WARN)

    def test_counts_older_than_their_validity_are_ignored(self) -> None:
        self.run_that_ends_in_the_same_error("session-1")
        self.run_that_ends_in_the_same_error("session-2")
        self.now += (self.config.cycle_validity_hours + 1) * 3600
        self.assertEqual(self.run_that_ends_in_the_same_error("session-3").action, Action.WARN)
        self.assertEqual(self.run_that_ends_in_the_same_error("session-4").action, Action.WARN)

    def test_counts_at_the_exact_validity_boundary_still_halt(self) -> None:
        self.run_that_ends_in_the_same_error("session-1")
        self.run_that_ends_in_the_same_error("session-2")
        self.now += self.config.cycle_validity_hours * 3600
        for number in range(3):
            self.step(command=f"make -j{number + 1}", result=FAILING, exit_code=2, gap=0, session="session-3")
        self.assertEqual(self.check(session="session-3").action, Action.HALT)

    def test_finishing_a_task_forgets_its_resumptions(self) -> None:
        self.run_that_ends_in_the_same_error("session-1")
        self.run_that_ends_in_the_same_error("session-2")
        self.guard.finish(TASK)
        self.assertEqual(self.run_that_ends_in_the_same_error("session-3").action, Action.WARN)

    def test_other_tasks_have_their_own_count(self) -> None:
        self.run_that_ends_in_the_same_error("session-1")
        self.run_that_ends_in_the_same_error("session-2")
        for number in range(3):
            event = replace(
                self.event(command=f"make -j{number + 1}", result=FAILING, exit_code=2), task="blog"
            )
            self.guard.record(event)
        self.assertEqual(self.guard.check(replace(self.event(), task="blog")).action, Action.WARN)


class NoChangeTest(GuardTestCase):
    def steps_without_change(self, count: int) -> None:
        for number in range(count):
            self.step(command=f"echo {number}", result="ok")

    def test_steps_without_a_change_in_the_worktree_warn_then_interrupt(self) -> None:
        self.steps_without_change(14)
        self.assertEqual(self.check().action, Action.FOLLOW)
        self.steps_without_change(1)
        verdict = self.check()
        self.assertEqual((verdict.action, verdict.kind), (Action.WARN, Kind.NO_CHANGE))
        self.steps_without_change(15)
        self.assertEqual(self.check().action, Action.INTERRUPT)

    def test_minutes_without_a_change_warn_even_with_few_steps(self) -> None:
        for number in range(3):
            self.step(command=f"echo {number}", result="ok", gap=15 * 60)
        self.assertEqual(self.check().kind, Kind.NO_CHANGE)

    def test_idle_worktree_with_zero_steps_warns_at_stall_minutes_and_interrupts_at_double(self) -> None:
        self.assertEqual(self.check().action, Action.FOLLOW)
        self.now += self.config.stall_minutes * 60
        verdict = self.check()
        self.assertEqual((verdict.action, verdict.kind), (Action.WARN, Kind.NO_CHANGE))
        self.now += self.config.stall_minutes * 60
        self.assertEqual(self.check().action, Action.INTERRUPT)

    def test_a_change_in_the_worktree_restarts_the_count(self) -> None:
        self.steps_without_change(20)
        self.assertEqual(self.check().kind, Kind.NO_CHANGE)
        self.fingerprint_value = "fingerprint-2"
        self.assertEqual(self.check().action, Action.FOLLOW)
        self.steps_without_change(5)
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_a_reviewer_that_only_reads_is_left_alone(self) -> None:
        self.steps_without_change(30)
        self.assertEqual(self.check(read_only=True).action, Action.FOLLOW)

    def test_waiting_for_an_external_queue_is_left_alone(self) -> None:
        self.steps_without_change(30)
        self.assertEqual(self.check(waiting=True).action, Action.FOLLOW)

    def test_a_recent_wait_among_the_steps_suspends_the_rule(self) -> None:
        self.steps_without_change(30)
        self.step(command="queue status", result="1 job queued")
        self.assertEqual(self.check().action, Action.FOLLOW)

    def test_a_signature_in_the_event_replaces_the_git_fingerprint(self) -> None:
        self.steps_without_change(20)
        self.assertEqual(self.check(diff_signature="a").kind, Kind.NO_CHANGE)
        self.assertEqual(self.check(diff_signature="b").action, Action.FOLLOW)

    def test_without_a_worktree_the_rule_stays_silent(self) -> None:
        self.steps_without_change(30)
        self.assertEqual(self.guard.check(self.event(command="")).action, Action.FOLLOW)

    def test_a_deleted_worktree_interrupts_only_if_it_was_seen_before(self) -> None:
        gone = self.root / "gone"
        self.assertEqual(self.guard.check(self.event(command=""), gone).action, Action.FOLLOW)
        work = self.root / "work"
        work.mkdir()
        self.assertEqual(self.guard.check(self.event(command=""), work).action, Action.FOLLOW)
        work.rmdir()
        verdict = self.guard.check(self.event(command=""), work)
        self.assertEqual((verdict.action, verdict.kind), (Action.INTERRUPT, Kind.MISSING_WORKTREE))


class WorktreeFingerprintTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        subprocess.run(["git", "init", "-q", str(self.work)], check=True)

    def test_it_changes_when_a_file_is_created_or_edited(self) -> None:
        empty = fingerprint(self.work)
        (self.work / "price.py").write_text("a = 1\n")
        created = fingerprint(self.work)
        (self.work / "price.py").write_text("a = 22\n")
        edited = fingerprint(self.work)
        self.assertEqual(len({empty, created, edited}), 3)

    def test_it_stays_equal_when_nothing_changes(self) -> None:
        (self.work / "price.py").write_text("a = 1\n")
        self.assertEqual(fingerprint(self.work), fingerprint(self.work))

    def test_a_watched_notes_file_counts_even_when_git_ignores_it(self) -> None:
        (self.work / ".gitignore").write_text("NOTES.md\n")
        before = fingerprint(self.work, ["NOTES.md"])
        (self.work / "NOTES.md").write_text("hypothesis\n")
        self.assertNotEqual(fingerprint(self.work, ["NOTES.md"]), before)

    def test_a_folder_that_is_not_a_git_copy_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as other, self.assertRaises(AdapterError):
            fingerprint(Path(other))

    def test_the_guard_follows_and_explains_when_the_fingerprint_is_unavailable(self) -> None:
        def unavailable(path: Path, files: object) -> str:
            raise AdapterError("git is not installed")

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        guard = LoopGuard(StateStore(Path(directory.name), time.time), load_config(), fingerprint=unavailable)
        verdict = guard.check(Event(task=TASK, session="session-1"), self.work)
        self.assertEqual(verdict.action, Action.FOLLOW)
        self.assertIn("not fingerprinted", verdict.diagnostic)


class FailOpenTest(GuardTestCase):
    def agent_file(self) -> Path:
        return next((self.root / "state" / "agents").glob("*.json"))

    def test_a_disabled_guard_always_follows(self) -> None:
        self.build_guard(replace(self.config, enabled=False))
        for _ in range(6):
            self.step(result="same output")
        verdict = self.precheck()
        self.assertEqual((verdict.action, verdict.diagnostic), (Action.FOLLOW, "disabled"))
        self.build_guard(replace(self.config, enabled=True))
        self.assertEqual(self.precheck().action, Action.FOLLOW)

    def test_a_corrupt_state_file_follows_and_starts_over(self) -> None:
        self.step(result="same output")
        self.agent_file().write_text('{"steps": ')
        verdict = self.check()
        self.assertEqual(verdict.action, Action.FOLLOW)
        self.assertIn("started over", verdict.diagnostic)
        for _ in range(3):
            self.step(result="same output")
        self.assertEqual(self.precheck().action, Action.BLOCK)

    def test_a_state_file_of_the_wrong_shape_follows_and_starts_over(self) -> None:
        self.step(result="same output")
        self.agent_file().write_text('{"steps": [1], "memory": {}}')
        self.assertIn("started over", self.check().diagnostic)

    def test_corrupt_resumption_counts_follow_with_a_diagnostic(self) -> None:
        self.fail_with_different_commands(3)
        (self.root / "state" / "cycles.json").write_text('{"web-shop": 5}')
        verdict = self.check()
        self.assertEqual(verdict.action, Action.FOLLOW)
        self.assertIn("check failed", verdict.diagnostic)

    def test_an_unwritable_state_directory_follows_with_a_diagnostic(self) -> None:
        blocked = self.root / "blocked"
        blocked.write_text("a file where the directory should be")
        guard = LoopGuard(StateStore(blocked, time.time), self.config)
        self.assertIn("record failed", guard.record(self.event()).diagnostic)

    def test_state_is_written_atomically_and_leaves_no_temporary_file(self) -> None:
        for _ in range(3):
            self.step(result="same output")
        self.check()
        names = [path.name for path in (self.root / "state").rglob("*") if path.is_file()]
        self.assertTrue(names)
        self.assertEqual([name for name in names if name.startswith(".") and name != ".cleaned"], [])

    def test_the_window_keeps_only_the_most_recent_steps(self) -> None:
        for number in range(self.config.window + 10):
            self.step(command=f"echo {number}", result="ok")
        stored = json.loads(self.agent_file().read_text())
        self.assertEqual(len(stored["steps"]), self.config.window)
        self.assertEqual(stored["memory"]["total_steps"], self.config.window + 10)


class CleaningTest(GuardTestCase):
    def age(self, path: Path, days: float) -> None:
        stamp = self.now - days * 86400
        os.utime(path, (stamp, stamp))

    def test_idle_agent_files_are_removed_and_recent_ones_kept(self) -> None:
        agents = self.root / "state" / "agents"
        self.step(session="old-session")
        (old,) = agents.glob("*.json")
        self.step(session="new-session")
        (new,) = set(agents.glob("*.json")) - {old}
        self.assertEqual(self.store.idle_files(2), [])
        self.age(old, 3)
        self.assertEqual(self.store.idle_files(2), [old])
        self.assertEqual(self.store.remove(self.store.idle_files(2)), 1)
        self.assertTrue(new.exists())
        self.assertFalse(old.exists())

    def test_recording_cleans_at_most_once_an_hour(self) -> None:
        self.step(session="old-session")
        stale = next((self.root / "state" / "agents").glob("*.json"))
        self.age(stale, 3)
        self.step(session="other-session")
        self.assertTrue(stale.exists(), "the first record already cleaned within the hour")
        self.now += 3601
        self.step(session="other-session")
        self.assertFalse(stale.exists())

    def test_cleaning_never_touches_the_resumption_counts(self) -> None:
        self.fail_with_different_commands(3)
        self.check()
        counts = self.root / "state" / "cycles.json"
        self.age(counts, 10)
        self.store.clean_when_due(2)
        self.assertTrue(counts.exists())


class RulesAreDeterministicTest(unittest.TestCase):
    def test_the_same_steps_and_facts_give_the_same_verdict(self) -> None:
        config = load_config()
        steps = [
            make_step(
                Event(task=TASK, session="s", tool="bash", arguments={"command": "make"}, result="x"),
                config,
                i,
            )
            for i in range(4)
        ]
        observation = Observation(now=100.0)
        memory = Memory(total_steps=4)
        self.assertEqual(
            evaluate(steps, memory, observation, config),
            evaluate(list(steps), memory, observation, config),
        )
        self.assertEqual(evaluate(steps, memory, observation, config).verdict.kind, Kind.SAME_CALL)

    def test_prior_resumptions_alone_decide_between_warning_and_halting(self) -> None:
        config = load_config()
        event = Event(
            task=TASK, session="s", tool="bash", arguments={"command": "make"}, result=FAILING, exit_code=2
        )
        steps = [make_step(replace(event, at=float(i)), config, 0) for i in range(3)]
        error = steps[-1].error
        assert error is not None
        memory = Memory(total_steps=3)
        for prior, expected in ((0, Action.WARN), (1, Action.WARN), (2, Action.HALT), (7, Action.HALT)):
            observation = Observation(now=10.0, prior_cycles={error: prior})
            outcome = evaluate(steps, memory, observation, config)
            self.assertEqual(outcome.verdict.action, expected, prior)
            self.assertEqual(outcome.new_cycle_error, error)

    def test_a_cycle_is_counted_once_per_run(self) -> None:
        config = load_config()
        event = Event(task=TASK, session="s", tool="bash", arguments={"command": "make"}, exit_code=2)
        steps = [make_step(replace(event, at=float(i)), config, 0) for i in range(3)]
        first = evaluate(steps, Memory(total_steps=3), Observation(now=10.0), config)
        second = evaluate(steps, first.memory, Observation(now=11.0), config)
        self.assertIsNotNone(first.new_cycle_error)
        self.assertIsNone(second.new_cycle_error)


class SignatureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config()

    def test_dates_clocks_durations_process_ids_and_addresses_are_ignored(self) -> None:
        first = "2026-01-02T03:04:05Z worker pid 4821 took 0.41s at 0x7f3a9c21d0 build abcdef1234567"
        second = "2026-03-04T10:11:12+02:00 worker pid 77 took 12 ms at 0x1122334455 build 7654321fedcba"
        self.assertEqual(normalize(first, self.config), normalize(second, self.config))

    def test_counts_and_line_numbers_are_treated_differently(self) -> None:
        self.assertNotEqual(normalize("3 failures", self.config), normalize("2 failures", self.config))
        self.assertEqual(
            normalize("price.py:12:5 error", self.config), normalize("price.py:40:9 error", self.config)
        )


class ConfigTest(unittest.TestCase):
    def write(self, text: str) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "loop_guard.yaml"
        path.write_text(text)
        return path

    def test_the_bundled_defaults_are_valid(self) -> None:
        config = load_config()
        self.assertEqual((config.repeat_limit, config.read_repeat_limit, config.error_limit), (3, 2, 3))

    def test_a_user_file_overrides_only_the_keys_it_names(self) -> None:
        config = load_config(self.write("repeat_limit: 5\nread_tools: [Cat]\n"))
        self.assertEqual((config.repeat_limit, config.error_limit), (5, 3))
        self.assertEqual(config.read_tools, frozenset({"cat"}))

    def test_a_time_limit_that_is_not_a_number_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "stall_minutes"):
            load_config(self.write("stall_minutes: .nan\n"))

    def test_a_user_file_may_replace_one_guidance_text(self) -> None:
        config = load_config(self.write("guidance:\n  halt: Open a ticket.\n"))
        self.assertEqual(config.guidance["halt"], "Open a ticket.")
        self.assertIn("same error", config.guidance["same_error"])

    def test_an_unknown_key_is_refused_with_the_allowed_names(self) -> None:
        with self.assertRaisesRegex(ConfigError, "repeat_limt"):
            load_config(self.write("repeat_limt: 5\n"))

    def test_a_value_below_its_minimum_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "window"):
            load_config(self.write("window: 1\n"))

    def test_an_invalid_pattern_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "error_line"):
            load_config(self.write("error_line: '('\n"))

    def test_a_file_that_is_not_a_mapping_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(self.write("- a\n- b\n"))


class EventTest(unittest.TestCase):
    def test_a_complete_event_is_accepted(self) -> None:
        event = Event.from_mapping({"task": TASK, "session": "s", "tool": "bash", "exit_code": 1, "at": 5})
        self.assertEqual(event.agent_id.key(), f"{TASK}|s|")

    def test_a_misspelled_field_is_refused_instead_of_ignored(self) -> None:
        with self.assertRaisesRegex(EventError, "read_onyl"):
            Event.from_mapping({"task": TASK, "session": "s", "read_onyl": True})

    def test_identity_is_required(self) -> None:
        with self.assertRaisesRegex(EventError, "session"):
            Event.from_mapping({"task": TASK})

    def test_a_wrong_type_names_the_field(self) -> None:
        with self.assertRaisesRegex(EventError, "exit_code"):
            Event.from_mapping({"task": TASK, "session": "s", "exit_code": "1"})

    def test_something_that_is_not_an_object_is_refused(self) -> None:
        with self.assertRaises(EventError):
            Event.from_mapping(["task"])


class CommandLineTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def run_command(
        self, arguments: list[str], text: str = "", environ: dict[str, str] | None = None
    ) -> tuple[int, str]:
        environ = {"ASTRONOUS_HOME": str(self.root / "home"), **(environ or {})}
        output = io.StringIO()
        code = main(arguments, environ=environ, stdin=io.StringIO(text), stdout=output)
        return code, output.getvalue()

    def call(self, **fields: Any) -> str:
        return json.dumps(
            {"task": TASK, "session": "s", "tool": "bash", "arguments": {"command": "make"}, **fields}
        )

    def test_recorded_repetitions_are_blocked_by_the_next_precheck(self) -> None:
        for _ in range(3):
            code, _ = self.run_command(["record"], self.call(result="same"))
            self.assertEqual(code, 0)
        code, output = self.run_command(["precheck"], self.call())
        verdict = json.loads(output)
        self.assertEqual(
            (code, verdict["action"], verdict["kind"], verdict["in_loop"]), (0, "block", "same_call", True)
        )
        self.assertTrue((self.root / "home" / "loop_guard").is_dir())

    def test_a_malformed_event_follows_with_a_diagnostic_and_exit_zero(self) -> None:
        code, output = self.run_command(["check"], "not json")
        verdict = json.loads(output)
        self.assertEqual((code, verdict["action"]), (0, "follow"))
        self.assertIn("unreadable", verdict["diagnostic"])

    def test_the_environment_switch_turns_the_guard_off(self) -> None:
        for _ in range(3):
            self.run_command(["record"], self.call(result="same"))
        _, output = self.run_command(["precheck"], self.call(), {"ASTRONOUS_LOOP_GUARD": "off"})
        self.assertEqual(json.loads(output)["diagnostic"], "disabled")

    def test_a_broken_configuration_exits_with_two_and_says_why(self) -> None:
        broken = self.root / "broken.yaml"
        broken.write_text("nonsense: 1\n")
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code, output = self.run_command(["--config", str(broken), "check"], self.call())
        self.assertEqual((code, output), (2, ""))
        self.assertIn("nonsense", errors.getvalue())

    def test_clean_lists_by_default_and_removes_only_with_apply(self) -> None:
        self.run_command(["record"], self.call())
        agents = self.root / "home" / "loop_guard" / "agents"
        stale = next(agents.glob("*.json"))
        os.utime(stale, (1, 1))
        _, listing = self.run_command(["clean"])
        self.assertIn(str(stale), listing)
        self.assertTrue(stale.exists())
        _, listing = self.run_command(["clean", "--apply"])
        self.assertIn("1 removed", listing)
        self.assertFalse(stale.exists())

    def test_finish_forgets_the_task_counts(self) -> None:
        for number in range(3):
            self.run_command(
                ["record"], self.call(arguments={"command": f"make {number}"}, result=FAILING, exit_code=2)
            )
        self.run_command(["check"], self.call(tool="", arguments=None))
        counts = self.root / "home" / "loop_guard" / "cycles.json"
        self.assertIn(TASK, json.loads(counts.read_text()))
        self.run_command(["finish", "--task", TASK])
        self.assertNotIn(TASK, json.loads(counts.read_text()))


class ReviewRegressionTest(GuardTestCase):
    def test_diff_signature_drives_no_change_without_a_worktree_path(self) -> None:
        for number in range(16):
            self.step(command=f"run {number}", result=f"out {number}")
        verdict = self.guard.check(self.event(command="", diff_signature="sig-1"), worktree=None)
        self.assertEqual((verdict.action, verdict.kind), (Action.WARN, Kind.NO_CHANGE))

    def test_earlier_waiting_or_writing_step_does_not_disable_later_same_call_loop(self) -> None:
        self.step(command="check-build", result="waiting in queue")
        for _ in range(5):
            self.step(command="check-build", result="identical failure output")
        verdict = self.check()
        self.assertEqual((Action.INTERRUPT, Kind.SAME_CALL), (verdict.action, verdict.kind))


if __name__ == "__main__":
    unittest.main()

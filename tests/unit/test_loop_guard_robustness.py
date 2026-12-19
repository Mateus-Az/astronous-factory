"""Input, clocks and neighbors that must not break the loop guard or make it judge wrong."""

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from astronous.common.errors import AdapterError
from astronous.safety.loop_guard import Action, Event, Kind
from astronous.safety.loop_guard.cli import main
from astronous.safety.loop_guard.model import AgentId
from astronous.safety.loop_guard.worktree import fingerprint
from tests.unit.test_loop_guard import FAILING, TASK, GuardTestCase


class EventTest(GuardTestCase):
    def test_null_fields_mean_not_given(self) -> None:
        event = Event.from_mapping(
            {"task": TASK, "session": "s", "agent": None, "tool": None, "error": None, "waiting": None}
        )
        self.assertEqual(event, Event(TASK, "s"))
        self.assertEqual(self.guard.record(event).diagnostic, "recorded")

    def test_text_that_is_not_unicode_is_recorded_and_judged(self) -> None:
        for _ in range(3):
            self.step(command="make \udcff\ud800", result="bad \udcff\ud800")
        self.assertEqual(self.precheck(command="make \udcff\ud800").action, Action.BLOCK)

    def test_two_agents_never_share_state_whatever_their_names(self) -> None:
        self.assertNotEqual(AgentId("a|b", "c").key(), AgentId("a", "b|c").key())


class ConcurrencyTest(GuardTestCase):
    def test_calls_that_end_together_are_all_remembered(self) -> None:
        workers = [
            threading.Thread(target=self.guard.record, args=(self.event(command=f"make {number}"),))
            for number in range(16)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        state = self.store.load(self.event().agent_id)
        self.assertEqual((len(state.steps), state.memory.total_steps), (16, 16))

    def test_a_step_recorded_while_git_answers_is_not_lost(self) -> None:
        def slow(path: Path, files: object) -> str:
            self.step(command="make during")
            return "fingerprint-1"

        with mock.patch.object(self.guard, "_fingerprint", slow):
            self.check()
        self.assertEqual(len(self.store.load(self.event().agent_id).steps), 1)


class ClockTest(GuardTestCase):
    def test_a_stall_is_seen_after_the_clock_is_set_back(self) -> None:
        self.check()
        self.now -= 86_400
        self.check()
        self.now += 3 * self.config.stall_minutes * 60
        self.assertEqual(self.check().kind, Kind.NO_CHANGE)

    def test_cleaning_goes_on_after_the_clock_is_set_back(self) -> None:
        self.step()
        (idle,) = (self.root / "state" / "agents").glob("*.json")
        self.now -= 10 * 86_400
        os.utime(idle, (self.now - 30 * 86_400,) * 2)
        self.guard.record(self.event(session="session-2"))
        self.assertFalse(idle.exists())


class CyclesTest(GuardTestCase):
    def test_expired_counts_of_other_tasks_are_dropped(self) -> None:
        for number in range(20):
            self.store.count_cycle(f"task-{number}", "e1", 6)
        self.now += 7 * 3600
        self.store.count_cycle("last", "e1", 6)
        stored = json.loads((self.root / "state" / "cycles.json").read_text())
        self.assertEqual(list(stored), ["last"])


class FingerprintTest(GuardTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.repo = self.root / "repo"
        (self.repo / "part").mkdir(parents=True)
        self.git("init", "-q")
        (self.repo / "part" / "a.txt").write_text("one")

    def git(self, *arguments: str) -> None:
        subprocess.run(["git", "-C", str(self.repo), *arguments], check=True, capture_output=True)

    def test_an_edit_is_seen_when_the_agent_works_in_a_part_of_the_repository(self) -> None:
        before = fingerprint(self.repo / "part")
        (self.repo / "part" / "a.txt").write_text("one and two")
        self.assertNotEqual(before, fingerprint(self.repo / "part"))

    @unittest.skipIf(sys.platform == "win32", "reason: Windows file names are always Unicode")
    def test_a_file_name_that_is_not_utf8_is_read(self) -> None:
        before = fingerprint(self.repo)
        (self.repo / os.fsdecode(b"caf\xe9")).write_text("x")
        self.assertNotEqual(before, fingerprint(self.repo))

    def test_a_status_that_git_cannot_give_is_not_a_change(self) -> None:
        (self.repo / ".git" / "index").write_text("damaged")
        with self.assertRaises(AdapterError):
            fingerprint(self.repo)

    def test_a_git_variable_of_the_caller_does_not_answer_for_another_repository(self) -> None:
        other = self.root / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        before = fingerprint(self.repo)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other)}):
            self.assertEqual(before, fingerprint(self.repo))


class CommandLineTest(GuardTestCase):
    def run_cli(self, *arguments: str, stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        environ = {"ASTRONOUS_HOME": str(self.root / "home")}
        with contextlib.redirect_stderr(err):
            code = main(
                arguments, environ=environ, stdin=io.StringIO(stdin), stdout=out, clock=lambda: self.now
            )
        return code, out.getvalue(), err.getvalue()

    def test_zero_days_lists_every_idle_agent(self) -> None:
        event = json.dumps({"task": TASK, "session": "s", "tool": "bash", "error": FAILING})
        self.run_cli("record", stdin=event)
        self.now += 60
        self.assertIn("1 idle", self.run_cli("clean", "--days", "0")[1])
        with self.assertRaises(SystemExit):
            self.run_cli("clean", "--days", "-1")

    def test_an_event_nested_too_deep_is_followed(self) -> None:
        code, out, _ = self.run_cli("check", stdin="[" * 200_000)
        self.assertEqual((code, json.loads(out)["action"]), (0, "follow"))

    def test_finish_with_damaged_counts_is_a_clear_error(self) -> None:
        counts = self.root / "home" / "loop_guard" / "cycles.json"
        counts.parent.mkdir(parents=True)
        counts.write_text("{not json")
        code, _, err = self.run_cli("finish", "--task", TASK)
        self.assertEqual(code, 1)
        self.assertIn("cycles.json", err)


if __name__ == "__main__":
    unittest.main()

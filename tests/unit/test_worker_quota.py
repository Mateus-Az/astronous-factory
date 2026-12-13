"""What a worker learns about the quota of its accounts: the declared program, its answer and how often it runs."""

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.worker.model import MachineSettings
from astronous.worker.quota import QuotaBoard, QuotaQuestions, to_notes

PRINT_FILE = "import os, sys; print(open(sys.argv[1] + '/limits.json').read(), os.environ['AGENT_HOME'] != sys.argv[1] or '')"
WEEK = {"used": "weekly.used_percent", "resets": "weekly.resets_at"}


class QuotaQuestionsTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home, self.now = Path(folder.name), 100.0
        self.board = QuotaBoard()
        self.questions = QuotaQuestions(self.board, lambda: self.now, timeout_s=10.0)

    def settings(self, code: str = PRINT_FILE, **reading: Any) -> MachineSettings:
        command = [sys.executable, "-c", code, "{account_home}"]
        adapter = {
            "start": ["agent-cli"],
            "environment": {"AGENT_HOME": "{account_home}", "EFFORT": "{effort}"},
            "quota_reading": {"command": command, "every": "10m", "windows": {"week": WEEK}, **reading},
        }
        accounts = {"account-a": {"home": str(self.home), "adapter": "events"}}
        return MachineSettings.from_dict({"adapters": {"events": adapter}, "accounts": accounts})

    def write(self, used: float) -> None:
        text = f'{{\n"weekly": {{"used_percent": {used}, "resets_at": 5000}}}}'
        (self.home / "limits.json").write_text(text)

    def test_program_of_the_adapter_is_asked_with_the_login_of_each_account(self) -> None:
        self.write(47)
        self.assertTrue(self.questions.ask(self.settings()))
        self.now += 3
        self.assertEqual(
            to_notes(self.board.waiting(), self.now),
            [
                {
                    "id": "account-a",
                    "windows": {"week": {"used_percent": 47.0, "resets_at": 5000.0, "age_s": 3.0}},
                }
            ],
        )

    def test_program_runs_once_per_pause_also_when_it_fails(self) -> None:
        with self.assertLogs("astronous.worker.quota", "WARNING") as logs:
            self.assertFalse(self.questions.ask(self.settings("raise SystemExit(3)")))
            self.assertFalse(self.questions.ask(self.settings("raise SystemExit(3)")))
        self.assertEqual(len(logs.output), 1)
        self.write(15)
        self.now += 599
        self.assertFalse(self.questions.ask(self.settings()))
        self.now += 1
        self.assertTrue(self.questions.ask(self.settings()))

    def test_late_missing_or_unrelated_answer_is_no_reading(self) -> None:
        self.questions = QuotaQuestions(self.board, lambda: self.now, timeout_s=0.3)
        cases = {
            "did not answer within 0.3 s": "import time; time.sleep(60)",
            "has the fields of `windows`": 'print(\'{"weekly": {"used_percent": null}}\')',
        }
        for message, code in cases.items():
            with self.subTest(message), self.assertLogs("astronous.worker.quota", "WARNING") as logs:
                self.assertFalse(self.questions.ask(self.settings(code)))
                self.assertIn(message, logs.output[0])
            self.now += 600
        self.assertEqual(self.board.waiting(), {})

    def test_adapter_without_a_program_asks_nothing(self) -> None:
        self.assertFalse(self.questions.ask(MachineSettings.from_dict({})))

    def test_reading_that_came_while_the_last_one_travelled_is_still_sent(self) -> None:
        self.write(47)
        self.questions.ask(self.settings())
        travelling = self.board.waiting()
        self.now += 600
        self.write(48)
        self.questions.ask(self.settings())
        self.board.sent(travelling)
        (note,) = to_notes(self.board.waiting(), self.now)
        self.assertEqual(note["windows"]["week"]["used_percent"], 48.0)
        self.board.sent(self.board.waiting())
        self.assertEqual(self.board.waiting(), {})


if __name__ == "__main__":
    unittest.main()

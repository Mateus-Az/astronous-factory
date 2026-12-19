"""The sandbox as a person or another program starts it, and the guide of its docs page."""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from astronous.safety.sandbox.system import IS_WINDOWS
from tests.unit.sandbox_world import SandboxTestCase

PAGE = Path(__file__).parents[2] / "docs" / "modules" / "sandbox.md"


class CommandLineTest(SandboxTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.root / "config").mkdir()
        self.settings = self.root / "config" / "sandbox.yaml"
        self.environ = {
            **os.environ,
            "ASTRONOUS_HOME": str(self.root),
            "PYTHONPATH": str(PAGE.parents[2] / "src"),
        }

    def sandbox(self, *arguments: str, text: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "astronous.safety.sandbox", *arguments],
            cwd=self.workspace, env=self.environ, input=text, capture_output=True, text=True, timeout=60,
        )  # fmt: skip

    def test_a_command_reads_input_and_returns_its_code_and_evidence(self) -> None:
        self.each_strong_backend()
        evidence = self.root / "evidence.json"
        answer = self.sandbox(
            "run",
            "--role",
            "reviewer",
            "--evidence",
            str(evidence),
            "--",
            "sh",
            "-c",
            "cat; exit 3",
            text="hello",
        )
        self.assertEqual((answer.stdout, answer.returncode), ("hello", 3), answer.stderr)
        self.assertIn(json.loads(evidence.read_text())["level"], ("isolated", "strict"))

    def test_a_machine_below_the_required_level_runs_nothing(self) -> None:
        self.settings.write_text("backends: [plain]\n", encoding="utf-8")
        answer = self.sandbox("run", "--role", "builder", "--", "touch", "ran")
        self.assertEqual(answer.returncode, 125)
        self.assertIn("isolated is required", answer.stderr)
        self.assertFalse((self.workspace / "ran").exists())
        self.assertEqual(self.sandbox("status").returncode, 125)

    def test_a_limit_gives_its_own_exit_code(self) -> None:
        self.settings.write_text("minimum: plain\nlimits: {time: 0.3, keep_free: 0}\n", encoding="utf-8")
        python = sys.executable if IS_WINDOWS else "python3"
        answer = self.sandbox("run", "--role", "builder", "--", python, "-c", "import time; time.sleep(20)")
        self.assertEqual(answer.returncode, 124)
        self.assertIn("ended by the time limit", answer.stderr)

    def test_mistakes_are_explained_without_a_traceback(self) -> None:
        run = ("run", "--role", "builder")
        for arguments, message in (
            ((*run, "--env", "NOT_SET", "--", "true"), "NOT_SET"),
            ((*run, "--minimum", "highest", "--", "true"), "minimum must be one of"),
            ((*run, "--workspace", "/", "--", "true"), "grant"),
            ((*run, "--host", "*", "--", "true"), "is not a host"),
            (run, "no command"),
        ):
            with self.subTest(message):
                answer = self.sandbox(*arguments)
                self.assertEqual(answer.returncode, 125)
                self.assertIn(message, answer.stderr)
                self.assertNotIn("Traceback", answer.stderr)

    def test_the_guide_of_the_docs_page_works_as_written(self) -> None:
        self.each_strong_backend()
        guide = re.search(r"```sh\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
        assert guide
        self.environ["PATH"] = f"{Path(sys.executable).parent}:{self.environ['PATH']}"
        answer = subprocess.run(
            ["bash", "-c", guide[1]], cwd=self.root, env=self.environ, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        for expected in ("tasks can run", "built", "Read-only file system", '"level"'):
            self.assertIn(expected, answer.stdout + answer.stderr)


if __name__ == "__main__":
    unittest.main()

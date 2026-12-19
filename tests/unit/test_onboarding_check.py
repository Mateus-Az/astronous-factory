"""Proving the commands: a temporary copy, permission first, and limits on time and output."""

import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

from astronous.common.processes import start_time
from astronous.interface.onboarding import detect, load_catalog, plan, run_checks, scan
from astronous.interface.onboarding.check import Planned, copy_project
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.model import Command
from astronous.interface.onboarding.runner import ProcessRunner, RunResult
from tests.unit import onboarding_world as world

CATALOG = load_catalog()
IGNORE = CATALOG.signals.ignore_dirs


def planned(*argv: str) -> Planned:
    return Planned(".", Command("test", argv, "test", 1.0))


class CheckTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = world.make_project(
            Path(self.temporary.name, "shop"), world.PYTHON, {".git/config": "x", "node_modules/a.js": ""}
        )
        self.runner = ProcessRunner()
        self.environ = {
            **os.environ,
            "PATH": os.environ["PATH"],
            "SECRET_TOKEN": "must-not-leak",
            "HOME": "/nowhere",
        }

    def run_one(self, *argv: str, timeout: float = 20.0) -> RunResult:
        return run_checks([planned(*argv)], self.root, IGNORE, self.runner, self.environ, timeout)[0].result

    def test_the_commands_come_from_the_plan_in_order_for_each_component(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = world.make_project(Path(temporary, "x"), world.CPP)
            found = detect(scan(root, IGNORE, CATALOG.readable_patterns()), CATALOG)
        self.assertEqual([item.command.kind for item in plan(found)], ["configure", "build", "test"])

    def test_a_command_runs_in_a_copy_and_the_project_is_not_changed(self) -> None:
        before = sorted(p.relative_to(self.root) for p in self.root.rglob("*"))
        result = self.run_one(
            sys.executable,
            "-c",
            "import pathlib; pathlib.Path('created.txt').write_text('x'); print(sorted(p.name for p in pathlib.Path('.').iterdir()))",
        )
        self.assertEqual(result.outcome, "passed")
        self.assertIn("created.txt", result.tail)
        self.assertEqual(before, sorted(p.relative_to(self.root) for p in self.root.rglob("*")))

    def test_git_data_and_ignored_folders_are_not_copied(self) -> None:
        result = self.run_one(sys.executable, "-c", "import os; print(sorted(os.listdir('.')))")
        self.assertNotIn(".git", result.tail)
        self.assertNotIn("node_modules", result.tail)

    def test_the_command_sees_only_a_minimal_environment(self) -> None:
        result = self.run_one(sys.executable, "-c", "import os; print(sorted(os.environ))")
        self.assertNotIn("SECRET_TOKEN", result.tail)
        self.assertIn("CI", result.tail)
        self.assertNotIn("/nowhere", result.tail)

    def test_a_failing_command_reports_its_exit_code_and_the_end_of_its_output(self) -> None:
        result = self.run_one(sys.executable, "-c", "print('boom'); raise SystemExit(3)")
        self.assertEqual((result.outcome, result.exit_code), ("failed", 3))
        self.assertIn("boom", result.tail)

    def test_a_hanging_command_is_stopped_with_its_children(self) -> None:
        marker = Path(self.temporary.name, "child-alive")
        code = "import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', sys.argv[1]])\ntime.sleep(60)"
        child = f"import time, pathlib; time.sleep(2); pathlib.Path({str(marker)!r}).write_text('x')"
        result = self.run_one(sys.executable, "-c", code, child, timeout=0.7)
        self.assertEqual(result.outcome, "timeout")
        time.sleep(2.5)
        self.assertFalse(marker.exists())

    def test_endless_output_is_cut_and_only_the_end_is_kept(self) -> None:
        result = self.run_one(
            sys.executable, "-c", "import sys\nwhile True: sys.stdout.write('x'*70000)", timeout=30
        )
        self.assertEqual(result.outcome, "too-much-output")
        self.assertLessEqual(len(result.tail), 4000)

    def test_a_program_that_is_not_installed_is_reported_not_raised(self) -> None:
        result = self.run_one("no-such-program-xyz", "--version")
        self.assertEqual(result.outcome, "missing")

    @unittest.skipIf(sys.platform == "win32", "reason: runs a POSIX sh script directly")
    def test_a_script_of_the_project_is_run_from_the_copy(self) -> None:
        script = self.root / "run.sh"
        script.write_text("#!/bin/sh\npwd\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        result = self.run_one("./run.sh")
        self.assertEqual(result.outcome, "passed")
        self.assertIn("astronous-check-", result.tail)

    @unittest.skipUnless(sys.platform == "win32", "reason: runs a Windows .cmd script directly")
    def test_a_windows_script_of_the_project_is_run_from_the_copy(self) -> None:
        script = self.root / "run.cmd"
        script.write_text(f'@"{sys.executable}" -c "import os; print(os.getcwd())"\r\n', encoding="utf-8")
        result = self.run_one("./run.cmd")
        self.assertEqual(result.outcome, "passed")
        self.assertIn("astronous-check-", result.tail)

    @unittest.skipUnless(sys.platform == "win32", "reason: tests Windows .cmd shim on PATH")
    def test_a_cmd_shim_on_path_runs_without_the_extension(self) -> None:
        bin_dir = Path(self.temporary.name, "bin")
        bin_dir.mkdir()
        (bin_dir / "fake-npm.cmd").write_text("@echo shim-ok\r\n", encoding="utf-8")
        env = {**self.environ, "PATH": f"{bin_dir}{os.pathsep}{self.environ['PATH']}"}
        result = run_checks([planned("fake-npm")], self.root, IGNORE, self.runner, env, 20.0)[0].result
        self.assertEqual(result.outcome, "passed")
        self.assertIn("shim-ok", result.tail)

    def test_the_copy_is_removed_afterwards(self) -> None:
        result = self.run_one(sys.executable, "-c", "import os; print(os.getcwd())")
        self.assertFalse(Path(result.tail.strip()).exists())

    def test_what_a_passing_command_leaves_running_is_ended(self) -> None:
        wait = "import sys, time; time.sleep(60)"
        start = f"import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', {wait!r}], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).pid)"
        done = ProcessRunner().run((sys.executable, "-c", start), self.root, 30, dict(os.environ))
        self.assertEqual(done.outcome, "passed", done.tail)
        child = int(done.tail)
        deadline = time.monotonic() + 10
        while start_time(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(start_time(child), "")

    def test_a_project_larger_than_the_limit_is_refused_before_anything_runs(self) -> None:
        import astronous.interface.onboarding.check as check

        original = check.MAX_COPY_FILES
        check.MAX_COPY_FILES = 2
        self.addCleanup(setattr, check, "MAX_COPY_FILES", original)
        with (
            tempfile.TemporaryDirectory() as target,
            self.assertRaisesRegex(OnboardingError, "run the commands yourself"),
        ):
            copy_project(self.root, Path(target), IGNORE)

    def test_links_in_the_project_are_not_copied(self) -> None:
        outside = Path(self.temporary.name, "outside.txt")
        outside.write_text("private")
        (self.root / "leak.txt").symlink_to(outside)
        with tempfile.TemporaryDirectory() as target:
            copy_project(self.root, Path(target), IGNORE)
            self.assertFalse((Path(target) / "leak.txt").exists())

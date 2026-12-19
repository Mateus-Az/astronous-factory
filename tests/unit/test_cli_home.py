"""`astronous init`, and the helpers that give the other command tests a home."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from astronous.cli.main import main
from astronous.cli.scaffold import create_home
from astronous.common import console
from astronous.config import load

EXAMPLES = Path(__file__).parents[2] / "examples"


def make_home(folder: Path, configuration: str) -> Path:
    """Write a configuration with its two secrets and return the path of the file."""
    create_home(folder)
    path = folder / "astronous.yaml"
    path.write_text(configuration, encoding="utf-8")
    return path


def example(name: str) -> str:
    return (EXAMPLES / name / "astronous.yaml").read_text(encoding="utf-8")


class CommandTest(unittest.TestCase):
    """Runs `main` the way the installed command does, in a home of its own."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "home"

    def run_command(self, *arguments: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        environment = mock.patch.dict(os.environ, {"ASTRONOUS_HOME": str(self.home)})
        with environment, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(arguments)
            except SystemExit as stop:
                code = int(stop.code or 0)
        return code, out.getvalue(), err.getvalue()


class InitTest(CommandTest):
    def test_new_home_is_valid_and_its_secrets_differ(self) -> None:
        code, text, _ = self.run_command("init")
        self.assertEqual((code, text.count("created ")), (0, 3))
        loaded = load(self.home / "astronous.yaml")
        self.assertTrue(any("none is enabled" in warning for warning in loaded.warnings))
        secrets = [self.home / "secrets" / name for name in ("worker", "operator")]
        self.assertNotEqual(secrets[0].read_text(), secrets[1].read_text())

    @unittest.skipIf(sys.platform == "win32", "reason: the mode of a file says nothing on Windows")
    def test_new_secrets_are_private(self) -> None:
        self.run_command("init")
        secrets = [self.home / "secrets" / name for name in ("worker", "operator")]
        self.assertEqual([path.stat().st_mode & 0o777 for path in secrets], [0o600, 0o600])

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows has access lists")
    def test_new_secrets_are_private_in_a_folder_that_everyone_reads(self) -> None:
        everyone = "*S-1-1-0"
        self.home.mkdir()
        subprocess.run(
            ["icacls", str(self.home), "/grant", f"{everyone}:(OI)(CI)R"], check=True, capture_output=True
        )
        self.run_command("init")
        saved = self.home / "access"
        for name, is_open in (
            ("astronous.yaml", True),
            ("secrets/worker", False),
            ("secrets/operator", False),
        ):
            subprocess.run(
                ["icacls", str(self.home / name), "/save", str(saved)], check=True, capture_output=True
            )
            with self.subTest(name):
                self.assertEqual(";;;WD)" in saved.read_text(encoding="utf-16-le"), is_open)

    def test_second_run_replaces_nothing_and_repairs_what_is_missing(self) -> None:
        self.run_command("init")
        (self.home / "astronous.yaml").write_text("mine")
        worker = (self.home / "secrets" / "worker").read_text()
        (self.home / "secrets" / "operator").unlink()
        _, text, _ = self.run_command("init")
        self.assertEqual((self.home / "astronous.yaml").read_text(), "mine")
        self.assertEqual((self.home / "secrets" / "worker").read_text(), worker)
        self.assertEqual(text.count("created "), 1)

    def test_secret_is_never_printed(self) -> None:
        _, text, _ = self.run_command("init", "--json")
        self.assertNotIn((self.home / "secrets" / "operator").read_text().strip(), text)


class ValidateTest(CommandTest):
    def test_every_example_is_valid_without_warnings(self) -> None:
        names = sorted(path.parent.name for path in EXAMPLES.glob("*/astronous.yaml"))
        self.assertEqual(names, ["game", "library", "web-site"])
        for name in names:
            with self.subTest(name):
                make_home(self.home, example(name))
                code, text, errors = self.run_command("validate")
                self.assertEqual((code, errors), (0, ""))
                self.assertIn("is valid: 1 projects", text)
                self.assertNotIn("warning", text)

    def test_broken_file_exits_with_one_and_lists_the_problems(self) -> None:
        path = make_home(self.home, example("library") + "\nprojectz: {}\n")
        code, text, errors = self.run_command("validate", str(path))
        self.assertEqual((code, text), (1, ""))
        self.assertIn('projectz: unknown key "projectz"; did you mean "projects"?', errors)

    def test_missing_file_says_how_to_create_it(self) -> None:
        code, _, errors = self.run_command("validate")
        self.assertEqual(code, 1)
        self.assertIn("run `astronous init`", errors)


class ConsoleTest(CommandTest):
    def write_arrow(self, is_windows: bool) -> bytes:
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252", errors="replace")
        with mock.patch.object(console, "IS_WINDOWS", is_windows), mock.patch.object(sys, "stdout", stream):
            console.prepare_console()
            print("queue \u2192 main", end="", flush=True)
        return raw.getvalue()

    def test_only_on_windows_the_console_becomes_utf8(self) -> None:
        self.assertEqual(self.write_arrow(is_windows=True), "queue \u2192 main".encode())
        self.assertEqual(self.write_arrow(is_windows=False), b"queue ? main")

    @unittest.skipUnless(sys.platform == "win32", "reason: only a Windows console has a code page")
    def test_a_path_outside_the_code_page_is_printed(self) -> None:
        home = self.home / "queue \u2192 main"
        environment = {
            **os.environ,
            "ASTRONOUS_HOME": str(home),
            "PYTHONUTF8": "0",
            "PYTHONIOENCODING": "cp1252",
        }
        done = subprocess.run(
            [sys.executable, "-m", "astronous.cli", "init"], env=environment, capture_output=True, timeout=60
        )
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        self.assertIn(str(home), done.stdout.decode("utf-8"))

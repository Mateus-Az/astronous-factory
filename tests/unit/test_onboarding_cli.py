"""The command line: flags for scripts, questions for people, and a write only after a yes."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import yaml

from astronous.interface.onboarding import cli, load_catalog
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.runner import RunResult
from tests.unit import onboarding_world as world


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = world.make_project(self.root / "shop", world.NODE, world.RISKY)
        self.config = self.root / "home" / "astronous.yaml"
        self.host = world.FakeHost()

    def main(
        self,
        *argv: str,
        answers: str = "",
        interactive: bool = False,
        runner: world.ScriptedRunner | None = None,
    ) -> tuple[int, str, str]:
        terminal, out, err = world.terminal(answers, interactive)
        code = cli.main(
            list(argv), host=self.host, runner=runner, terminal=terminal, environ={"PATH": os.environ["PATH"]}
        )
        return code, out.getvalue(), err.getvalue()

    def add(self, *extra: str, **keywords: object) -> tuple[int, str, str]:
        return self.main(
            "add",
            str(self.project),
            "--config",
            str(self.config),
            "--repository",
            "ssh://git.example/shop.git",
            *extra,
            **keywords,
        )  # type: ignore[arg-type]

    def test_without_a_yes_the_proposal_is_shown_and_nothing_is_written(self) -> None:
        code, out, _ = self.add()
        self.assertEqual(code, 0)
        self.assertIn("shop-tests", out)
        self.assertIn("Nothing was written", out)
        self.assertFalse(self.config.exists())

    def test_the_project_is_never_changed(self) -> None:
        before = sorted(p.relative_to(self.project) for p in self.project.rglob("*"))
        self.add("--yes")
        self.assertEqual(before, sorted(p.relative_to(self.project) for p in self.project.rglob("*")))

    def test_a_missing_fact_stops_a_script_with_the_flag_that_answers_it(self) -> None:
        code, out, err = self.main("add", str(self.project), "--config", str(self.config), "--yes")
        self.assertEqual(code, 3)
        self.assertIn("--repository", out)
        self.assertIn("Nothing was written", err)
        self.assertFalse(self.config.exists())

    def test_a_person_is_asked_only_what_is_missing_and_then_confirms(self) -> None:
        only_notes = world.make_project(self.root / "notes", {"readme.txt": "x"})
        answers = "ssh://git.example/notes.git\nmake verify\ny\n"
        code, out, _ = self.main(
            "add", str(only_notes), "--config", str(self.config), answers=answers, interactive=True
        )
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n  (--"), 2)
        data = yaml.safe_load(self.config.read_text())
        self.assertEqual(data["gates"]["notes-tests"]["steps"]["test"], ["make", "verify"])

    def test_answering_no_writes_nothing(self) -> None:
        self.main(
            "add",
            str(self.project),
            "--config",
            str(self.config),
            "--repository",
            "ssh://x/y.git",
            answers="n\n",
            interactive=True,
        )
        self.assertFalse(self.config.exists())

    def test_no_input_never_asks_even_on_a_terminal(self) -> None:
        code, out, _ = self.main(
            "add",
            str(self.project),
            "--config",
            str(self.config),
            "--no-input",
            answers="ssh://x/y.git\n",
            interactive=True,
        )
        self.assertEqual(code, 3)
        self.assertNotIn("(--repository)", out)

    def test_a_command_flag_is_split_into_arguments_and_no_shell_reads_it(self) -> None:
        marker = self.root / "shell-ran"
        self.add("--yes", "--test", f"echo 'a b' ; touch {marker}")
        steps = yaml.safe_load(self.config.read_text())["gates"]["shop-tests"]["steps"]["test"]
        self.assertEqual(steps[:2], ["echo", "a b"])
        self.assertFalse(marker.exists())

    def test_an_empty_or_unclosed_command_is_refused(self) -> None:
        self.assertEqual(self.add("--test", "'unclosed")[0], 1)
        self.assertEqual(self.add("--test", "  ")[0], 1)

    def test_json_output_is_data_for_scripts(self) -> None:
        code, out, _ = self.add("--json", "--yes")
        data = json.loads(out)
        self.assertEqual((code, data["project"], data["questions"]), (0, "shop", []))
        self.assertEqual(data["written"], str(self.config))

    def test_a_second_add_with_the_same_name_is_refused_and_the_file_is_unchanged(self) -> None:
        self.add("--yes")
        before = self.config.read_text()
        code, _, err = self.add("--yes")
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertEqual(self.config.read_text(), before)

    def test_an_extra_stack_file_teaches_a_new_stack_without_code(self) -> None:
        stacks = self.root / "stacks"
        stacks.mkdir()
        (stacks / "elixir.yaml").write_text(
            "name: elixir\nlabel: Elixir\nmarkers: [mix.exs]\nextensions: [.ex]\n"
            "commands:\n  test:\n    - {argv: [mix, test], file: mix.exs, confidence: 0.9, reason: mix.exs is present}\n"
        )
        world.make_project(self.root / "ex", {"mix.exs": "x", "lib/a.ex": ""})
        code, out, _ = self.main(
            "add",
            str(self.root / "ex"),
            "--config",
            str(self.config),
            "--stacks",
            str(stacks),
            "--repository",
            "ssh://x/e.git",
        )
        self.assertEqual(code, 0)
        self.assertIn("test: [mix, test]", out)

    def test_a_broken_stack_file_is_refused_with_its_name(self) -> None:
        stacks = self.root / "stacks"
        stacks.mkdir()
        (stacks / "bad.yaml").write_text("name: bad\nlabel: Bad\n")
        code, _, err = self.main("add", str(self.project), "--stacks", str(stacks))
        self.assertEqual(code, 1)
        self.assertIn("bad.yaml", err)

    def test_a_path_that_is_not_a_folder_is_refused(self) -> None:
        code, _, err = self.main("add", str(self.root / "absent"))
        self.assertEqual(code, 1)
        self.assertIn("give the folder of the project", err)

    def test_check_shows_the_commands_and_runs_nothing_without_permission(self) -> None:
        runner = world.ScriptedRunner()
        code, out, _ = self.main("check", str(self.project), runner=runner)
        self.assertEqual(code, 0)
        self.assertIn("npm run test", out)
        self.assertIn("Nothing ran", out)
        self.assertEqual(runner.calls, [])

    def test_check_with_permission_runs_every_command_in_a_copy(self) -> None:
        runner = world.ScriptedRunner()
        npm = self.root / "bin"
        npm.mkdir()
        fake = npm / ("npm.cmd" if sys.platform == "win32" else "npm")
        fake.write_text("@echo ok\r\n" if sys.platform == "win32" else "#!/bin/sh\n")
        fake.chmod(0o755)
        terminal, out, _ = world.terminal()
        code = cli.main(
            ["check", str(self.project), "--allow-run"],
            host=self.host,
            runner=runner,
            terminal=terminal,
            environ={"PATH": str(npm)},
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [call[:3] for call in runner.calls],
            [("npm", "run", "build"), ("npm", "run", "lint"), ("npm", "run", "test")],
        )
        self.assertTrue(all(cwd != self.project for cwd in runner.cwds))
        self.assertIn("3 passed, 0 did not", out.getvalue())

    def test_check_exits_with_one_when_a_command_fails(self) -> None:
        runner = world.ScriptedRunner({"npm": RunResult("failed", 1, 0.1, "tests failed\n")})
        npm = self.root / "bin"
        npm.mkdir()
        fake = npm / ("npm.cmd" if sys.platform == "win32" else "npm")
        fake.write_text("@echo ok\r\n" if sys.platform == "win32" else "#!/bin/sh\n")
        fake.chmod(0o755)
        terminal, out, _ = world.terminal()
        code = cli.main(
            ["check", str(self.project), "--allow-run"],
            host=self.host,
            runner=runner,
            terminal=terminal,
            environ={"PATH": str(npm)},
        )
        self.assertEqual(code, 1)
        self.assertIn("tests failed", out.getvalue())

    def test_check_with_nothing_to_run_says_how_to_name_a_command(self) -> None:
        empty = world.make_project(self.root / "empty", {"a.txt": "x"})
        code, _, err = self.main("check", str(empty))
        self.assertEqual(code, 1)
        self.assertIn("--test", err)

    def test_doctor_exit_code_follows_the_failures(self) -> None:
        self.assertEqual(self.main("doctor", "--home", str(self.root))[0], 0)
        self.host.programs = {}
        code, out, _ = self.main("doctor", "--home", str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("fix:", out)

    def test_doctor_json(self) -> None:
        code, out, _ = self.main("doctor", "--home", str(self.root), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["summary"]["fail"], 0)

    def test_the_module_runs_with_python_dash_m(self) -> None:
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "astronous.interface.onboarding",
                "add",
                str(self.project),
                "--repository",
                "ssh://x/y.git",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            env={**os.environ, "ASTRONOUS_HOME": str(self.root / "h2"), "PYTHONPATH": "src"},
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((self.root / "h2" / "astronous.yaml").exists())


class CatalogTest(unittest.TestCase):
    def test_the_packaged_stacks_are_the_nine_the_product_promises(self) -> None:
        names = {stack.name for stack in load_catalog().stacks}
        self.assertEqual(names, {"python", "node", "java", "go", "rust", "cpp", "dotnet", "game", "unknown"})

    def test_a_stack_with_a_wrong_confidence_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "x.yaml").write_text(
                "name: x\nlabel: X\nmarkers: [a]\ncommands:\n  test:\n    - {argv: [a], confidence: 3, reason: r}\n"
            )
            with self.assertRaisesRegex(OnboardingError, "x.yaml"):
                load_catalog(Path(folder))

    def test_an_extra_stack_with_the_same_name_replaces_the_packaged_one(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "py.yaml").write_text("name: python\nlabel: My Python\nmarkers: [setup.py]\n")
            stacks = {stack.name: stack for stack in load_catalog(Path(folder)).stacks}
        self.assertEqual(stacks["python"].label, "My Python")
        with redirect_stdout(io.StringIO()):
            self.assertIn("node", stacks)

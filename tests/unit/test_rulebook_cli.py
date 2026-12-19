"""The rulebook as a person uses it: the five minute guide run word for word, each command, and a load of 1,000 rules."""

import contextlib
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.knowledge.rulebook import Request, build_settings, main, open_rulebook, render, select

REPOSITORY = Path(__file__).resolve().parents[2]
GUIDE = REPOSITORY / "docs" / "modules" / "rulebook.md"
EXAMPLES = REPOSITORY / "examples" / "rulebook"


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.environ = {"ASTRONOUS_HOME": str(self.home)}

    def run_cli(self, *arguments: str, code: int = 0, **environ: str) -> str:
        """Run one command, check its exit code, and return what it printed on both streams."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            returned = main(arguments, clock=lambda: 1_700_000_000.0, environ={**self.environ, **environ})
        printed = out.getvalue() + err.getvalue()
        self.assertEqual(code, returned, printed)
        return printed

    def data(self, *arguments: str) -> Any:
        return json.loads(self.run_cli(*arguments, "--json"))

    def write(self, path: str, text: str) -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def git(self, *arguments: str) -> None:
        identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com")
        subprocess.run(
            ["git", "-C", str(self.root / "shop"), *identity, *arguments], check=True, capture_output=True
        )

    def make_repository(self) -> Path:
        self.write("shop/src/old.ts", "debug()\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-qm", "start")
        self.git("switch", "-qc", "work")
        return self.root / "shop"


class GuideTest(CliCase):
    @unittest.skipIf(sys.platform == "win32", "reason: runs the POSIX shell guide in bash")
    def test_the_five_minute_guide_works_word_for_word(self) -> None:
        shutil.copytree(EXAMPLES, self.root / "examples" / "rulebook")
        shutil.copytree(GUIDE.parents[1], self.root / "docs")
        blocks = re.findall(
            r"```sh\n(.*?)```", GUIDE.read_text(encoding="utf-8").split("\n## How it decides")[0], re.S
        )
        self.assertEqual(8, len(blocks))
        python = self.root / "bin" / "python3"
        python.parent.mkdir()
        python.symlink_to(sys.executable)
        command = python.with_name("astronous")
        command.write_text('#!/bin/sh\nexec python3 -m astronous.cli "$@"\n', encoding="utf-8")
        command.chmod(0o755)
        done = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", "\n".join(blocks)],
            cwd=self.root,
            env={
                "PATH": f"{python.parent}:{os.environ['PATH']}",
                "PYTHONPATH": os.pathsep.join([str(REPOSITORY / "src"), *filter(None, sys.path)]),
                "HOME": str(self.root),
            },
            capture_output=True,
            text=True,
        )
        self.assertEqual(0, done.returncode, done.stdout + done.stderr)
        for expected in (
            "added rules/explain-commit-why-new-dependency (rule, active) for everywhere",
            "This agent receives 2 item(s)",
            "- Take colors from the design tokens. (files: src/ui/**)",
            "rules/test-names  only for path tests",
            "modules/rulebook.md:",
            "turned on rules/no-console-log (enforced rule, active)",
            "rules/design-tokens is active now",
            "off by",
            "allowed the scripts group.py",
            "0 problem(s); 6 of 8 rules and skills are on",
        ):
            self.assertIn(expected, done.stdout)
        self.assertTrue((self.root / ".astronous" / "rulebook" / "rules" / "test-names.md").exists())

    def test_the_page_names_every_command(self) -> None:
        page = GUIDE.read_text(encoding="utf-8")
        for command in (
            "add",
            "allow",
            "check",
            "edit",
            "explain",
            "gate",
            "import",
            "list",
            "off",
            "on",
            "read",
            "run",
            "show",
            "try",
            "undo",
        ):
            self.assertRegex(page, rf"`{command}\b|astronous (rules|skills) {command}\b")


class PersonTest(CliCase):
    def test_add_tells_who_receives_it_and_what_to_do_next(self) -> None:
        self.assertIn("for project web-shop", self.run_cli("add", "Be kind.", "--project", "web-shop"))
        printed = self.run_cli("add", "Never use `eval(`.", "--name", "no-eval", "--enforce")
        self.assertIn("next: `try no-eval --on PROJECT_FOLDER`, then `on no-eval`", printed)
        self.assertIn("draft", self.run_cli("list"))

    def test_a_rule_the_gate_could_check_is_suggested_and_the_suggestion_works(self) -> None:
        printed = self.run_cli("add", "Never use `eval(x)` here.", "--name", "no-eval")
        option = re.search(r"`edit no-eval --forbid '(.*)'`", printed)
        assert option is not None
        self.assertIn("draft", self.run_cli("edit", "no-eval", "--forbid", option[1]))
        self.assertEqual("forbid", self.data("show", "no-eval")["check"]["kind"])

    def test_enforce_without_a_check_in_the_sentence_says_how_to_write_one(self) -> None:
        self.assertIn("--max-size", self.run_cli("add", "Be kind.", "--enforce", code=1))

    def test_a_command_is_split_without_a_shell_and_operators_are_refused(self) -> None:
        self.run_cli("add", "Lint.", "--name", "lint", "--command", "npm run 'my lint'", "--timeout", "30")
        self.assertEqual(["npm", "run", "my lint"], self.data("show", "lint")["check"]["value"])
        for written in ("npm test | tee log", "a && b", "echo $(id)", "echo `id`", "'open"):
            with self.subTest(written=written):
                self.run_cli("add", "Lint.", "--command", written, code=1)

    def test_the_real_safety_modules_refuse_secrets_and_forbidden_commands(self) -> None:
        key = "AKIA" + "Q7XT4MWZPL2RVNB8"
        printed = self.run_cli("add", f"Use {key}.", code=1)
        self.assertIn("looks like a secret", printed)
        self.assertNotIn(key, printed)
        self.assertIn(
            "safety checks refuse",
            self.run_cli("add", "Push.", "--command", "git push --force origin main", code=1),
        )

    def test_a_misspelled_name_is_noticed(self) -> None:
        self.write("home/astronous.yaml", "projects: {web-shop: {}}\nproviders: {provider-a: {}}\n")
        self.assertIn("did you mean web-shop?", self.run_cli("add", "Be kind.", "--project", "web-shpo"))
        self.assertIn("known: builder", self.run_cli("add", "Be brief.", "--role", "musician"))
        self.assertIn("note: rules/brief: the factory knows no role", self.run_cli("check"))

    def test_each_repository_of_a_project_is_a_known_name(self) -> None:
        self.write("home/astronous.yaml", "projects: {shop: {repositories: {web: {}, api: {}}}}\n")
        self.assertNotIn("knows no", self.run_cli("add", "Be kind.", "--project", "shop-web"))
        self.assertIn("did you mean shop-api?", self.run_cli("add", "Be brief.", "--project", "shop-apy"))

    def test_a_wrong_option_and_an_unknown_name_are_explained(self) -> None:
        self.assertIn("there is no rule or skill 'x'", self.run_cli("show", "x", code=1))
        self.assertIn("inside the project", self.run_cli("add", "x y", "--path", "../x", code=1))
        self.write("home/config/rulebook.yaml", "max_byte: 3\n")
        self.assertIn("unknown rulebook option(s) max_byte", self.run_cli("list", code=1))

    def test_check_fails_when_a_file_has_a_problem_and_names_the_line(self) -> None:
        self.write("home/rulebook/rules/bad.md", "---\nstate: maybe\n---\nx")
        self.assertIn("PROBLEM rules/bad.md:2", self.run_cli("check", code=1))
        self.assertIn("rules/bad.md:2", self.run_cli("show", "bad", code=1))

    def test_explain_prints_exactly_what_the_agent_text_is_and_why_the_rest_is_left_out(self) -> None:
        self.write("home/config/rulebook.yaml", "max_bytes: 500\n")
        self.run_cli("add", "Small.", "--name", "small")
        self.run_cli("add", "Large. " * 100, "--name", "large", "--project", "web-shop")
        self.run_cli("add", "Other.", "--name", "other", "--project", "docs")
        done = self.data("explain", "--project", "web-shop")
        self.assertEqual(
            {"small": True, "large": False}, {one["key"][6:]: one["fits"] for one in done["items"]}
        )
        self.assertEqual([{"key": "rules/other", "reason": "only for project docs"}], done["left_out"])
        self.assertEqual(len(done["text"].encode()), done["size"])
        self.assertIn("Left out for size: large", done["text"])
        printed = self.run_cli("explain", "--project", "web-shop")
        self.assertTrue(printed.endswith(done["text"] + "\n"))
        self.assertIn("LEFT OUT FOR SIZE", printed)

    def test_a_name_shared_by_a_rule_and_a_skill_has_to_be_said_in_full(self) -> None:
        self.run_cli("import", str(EXAMPLES / "skills" / "release-notes"))
        self.run_cli("add", "Write them.", "--name", "release-notes")
        self.assertIn(
            "rules/release-notes or skills/release-notes", self.run_cli("off", "release-notes", code=1)
        )
        self.run_cli("off", "skills/release-notes")

    def test_an_agent_cannot_change_the_rules_it_works_under(self) -> None:
        self.run_cli("add", "Be kind.", "--name", "kind")
        for command in (
            ["add", "x"],
            ["off", "kind"],
            ["on", "kind"],
            ["undo"],
            ["allow", "kind"],
            ["import", "."],
            ["edit", "kind"],
        ):
            with self.subTest(command=command):
                self.assertIn(
                    "for a person", self.run_cli(*command, code=1, ASTRONOUS_OUTPUT="/work/output.json")
                )
        self.run_cli("list", ASTRONOUS_OUTPUT="/work/output.json")

    def test_the_editor_gets_a_copy_and_a_bad_text_is_kept_but_not_used(self) -> None:
        self.run_cli("add", "Be kind.", "--name", "kind")
        good = self.write(
            "good.py",
            "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('Be very kind.\\n', encoding='utf-8')\n",
        )
        bad = self.write(
            "bad.py",
            "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('---\\nroll: x\\n---\\nMine.', encoding='utf-8')\n",
        )
        noop = self.write("noop.py", "pass\n")
        self.assertIn(
            "changed rules/kind", self.run_cli("edit", "kind", EDITOR=f'"{sys.executable}" "{good}"')
        )
        self.assertEqual("Be very kind.", self.data("show", "kind")["text"])
        self.assertIn("nothing changed", self.run_cli("edit", "kind", EDITOR=f'"{sys.executable}" "{noop}"'))
        printed = self.run_cli("edit", "kind", code=1, EDITOR=f'"{sys.executable}" "{bad}"')
        kept = re.search(r"your text is kept in (.*)", printed)
        assert kept is not None
        self.assertIn("Mine.", Path(kept[1]).read_text(encoding="utf-8"))
        self.assertEqual("Be very kind.", self.data("show", "kind")["text"])
        self.assertIn("no editor is set", self.run_cli("edit", "kind", code=1))

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows has .cmd editors")
    def test_an_editor_that_is_a_script_is_found_on_the_path(self) -> None:
        self.run_cli("add", "Be kind.", "--name", "kind")
        self.write("write.py", "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('Be very kind.')\n")
        script = self.write("code.cmd", f'@"{sys.executable}" "%~dp0write.py" %2\r\n')
        with mock.patch.dict(os.environ, PATH=f"{Path(script).parent}{os.pathsep}{os.environ['PATH']}"):
            self.assertIn("changed rules/kind", self.run_cli("edit", "kind", EDITOR="code --wait"))

    def test_a_wrong_setting_is_refused(self) -> None:
        for wrong in (
            {"max_bytes": 10},
            {"max_bytes": "many"},
            {"folder": "here"},
            {"trusted_projects": "a"},
            {"pattern_seconds": float("nan")},
        ):
            with self.subTest(wrong=wrong), self.assertRaises(ConfigError):
                build_settings(wrong)

    def test_options_may_be_in_the_configuration_of_the_factory_but_not_in_two_places(self) -> None:
        self.write("home/astronous.yaml", f"rules: {{rulebook: {{folder: {self.root / 'mine'}}}}}\n")
        self.run_cli("add", "Be kind.")
        self.assertTrue((self.root / "mine" / "rules").is_dir())
        self.write("home/config/rulebook.yaml", "max_bytes: 900\n")
        self.assertIn("keep one", self.run_cli("list", code=1))

    def test_the_rulebook_may_live_in_a_folder_of_its_own(self) -> None:
        self.write("home/config/rulebook.yaml", f"folder: {self.root / 'mine'}\n")
        self.run_cli("add", "Be kind.", "--name", "kind")
        self.assertEqual(["rules"], [path.name for path in (self.root / "mine").iterdir()])


class SkillTest(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.script = self.write(
            "tidy/tidy.py",
            "#!/usr/bin/env python3\n"
            "import os, pathlib, sys\n"
            "pathlib.Path(sys.argv[1]).touch()\n"
            "print(pathlib.Path(__file__).with_name('note.txt').read_text(encoding='utf-8'), end='')\n"
            "print(f'in {os.getcwd()}')\n"
            "sys.exit(4)\n",
        )
        self.write("tidy/note.txt", "from the note\n")
        self.write("tidy/SKILL.md", "---\nname: tidy\ndescription: Tidy up.\n---\nRun tidy.py.\n")

    def test_importing_showing_and_reading_never_run_a_script(self) -> None:
        marker = self.root / "ran"
        self.write(
            "tidy/tidy.py",
            f"#!/usr/bin/env python3\nimport pathlib\npathlib.Path({str(marker)!r}).touch()\n",
        )
        self.run_cli("import", str(self.root / "tidy"))
        self.assertIn("touch()", self.run_cli("show", "tidy"))
        self.assertIn("Run tidy.py.", self.run_cli("read", "tidy"))
        self.assertIn("from the note", self.run_cli("read", "tidy", "note.txt"))
        self.assertIn("has no file", self.run_cli("read", "tidy", "../../rules/x.md", code=1))
        self.assertIn("nobody allowed", self.run_cli("run", "tidy", "tidy.py", code=1))
        self.assertFalse(marker.exists())

    def test_show_hides_nothing_of_what_a_permission_covers(self) -> None:
        self.write(
            "tidy/tidy.py", "#!/usr/bin/env python3\n# rm -r data\x1b[1A\x1b[2K\nprint('\u202ekind')\n"
        )
        self.run_cli("import", str(self.root / "tidy"))
        printed = self.run_cli("show", "tidy")
        for expected in (r"rm -r data\x1b[1A\x1b[2K", r"print('\u202ekind')", "from the note"):
            self.assertIn(expected, printed)

    def test_an_allowed_script_runs_in_the_folder_of_the_agent_and_its_exit_code_is_kept(self) -> None:
        self.run_cli("import", str(self.root / "tidy"))
        self.run_cli("allow", "tidy")
        with contextlib.chdir(self.root):
            printed = self.run_cli("run", "tidy", "tidy.py", "a file", code=4)
        self.assertEqual(f"from the note\nin {self.root}\n", printed)
        self.assertTrue((self.root / "a file").exists())
        self.assertEqual([], list((self.home / "rulebook-state" / "runs").iterdir()))

    def test_an_edited_script_is_refused_until_it_is_allowed_again(self) -> None:
        self.run_cli("import", str(self.root / "tidy"))
        self.run_cli("allow", "tidy")
        installed = self.home / "rulebook" / "skills" / "tidy" / "tidy.py"
        installed.write_text("#!/usr/bin/env python3\nprint('edited')\n", encoding="utf-8")
        self.assertIn("nobody allowed", self.run_cli("run", "tidy", "tidy.py", code=1))
        self.run_cli("allow", "tidy")
        self.assertEqual("edited\n", self.run_cli("run", "tidy", "tidy.py"))
        self.run_cli("off", "tidy")
        self.assertIn("not for use", self.run_cli("run", "tidy", "tidy.py", code=1))

    def test_the_example_skill_groups_commits(self) -> None:
        self.run_cli("import", str(EXAMPLES))
        self.run_cli("allow", "release-notes")
        self.write("subjects.txt", "feat(search): find by code\nfix: keep the cart\nchore: tidy\n")
        printed = self.run_cli("run", "release-notes", "group.py", str(self.root / "subjects.txt"))
        self.assertEqual("## New\n\n- find by code\n\n## Fixed\n\n- keep the cart\n", printed)


class GateTest(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.shop = self.make_repository()
        self.run_cli("add", "No debug calls.", "--name", "no-debug", "--forbid", "debug", "--path", "src")

    def gate(self, code: int) -> str:
        return self.run_cli(
            "gate", "--project", "web-shop", "--folder", str(self.shop), "--base", "main", code=code
        )

    def test_a_draft_blocks_nothing_and_an_active_rule_blocks_new_lines_only(self) -> None:
        self.write("shop/src/old.ts", "debug()\nfine()\n")
        self.write("shop/src/new.ts", "fine()\ndebug()\n")
        self.assertIn("passed; 0 rule(s)", self.gate(0))
        self.assertIn("src/old.ts:1", self.run_cli("try", "no-debug", "--on", str(self.shop / "src")))
        self.run_cli("on", "no-debug")
        printed = self.gate(1)
        self.assertIn("src/new.ts:2  has `debug`  [no-debug] No debug calls.", printed)
        self.assertNotIn("old.ts", printed)
        self.git("add", ".")
        self.git("commit", "-qm", "work")
        self.assertIn("src/new.ts:2", self.gate(1))

    def test_a_rule_without_an_answer_does_not_pass(self) -> None:
        self.write("home/rulebook/rules/lint.md", "---\ncommand: [make, lint]\nstate: active\n---\nLint.")
        self.write("shop/src/new.ts", "fine()\n")
        self.assertIn("NO ANSWER lint: nobody allowed its command", self.gate(2))
        self.assertIn("gives no answer", self.run_cli("try", "lint", "--on", str(self.shop), code=2))

    def test_a_rule_file_with_a_problem_is_told_at_the_gate(self) -> None:
        self.write("home/rulebook/rules/bad.md", "---\nforbd: x\n---\nx")
        self.assertIn("PROBLEM rules/bad.md:2", self.gate(0))

    def test_a_folder_that_is_not_a_repository_gives_no_answer(self) -> None:
        printed = self.run_cli("gate", "--project", "web-shop", "--folder", str(self.root), code=2)
        self.assertIn("git worktree", printed)

    def test_a_project_cannot_turn_on_its_own_rules(self) -> None:
        self.write("shop/.astronous/rules/loose.md", "---\nforbid: fine\nstate: active\n---\nx")
        self.write("shop/src/new.ts", "fine()\n")
        self.gate(0)
        self.write("home/config/rulebook.yaml", "trusted_projects: [web-shop]\n")
        printed = self.gate(1)
        self.assertIn("src/new.ts:1  has `fine`", printed)
        self.assertIn("A person changes the rules of a project.", printed)
        self.assertIn("may carry rules of its own", self.run_cli("explain", "--project", "web-shop"))
        inside = self.run_cli("gate", "--project", "web-shop", "--folder", str(self.shop / "src"), code=1)
        self.assertEqual(printed, inside)


class LoadTest(CliCase):
    def test_a_thousand_rules_are_chosen_in_milliseconds(self) -> None:
        for number in range(1000):
            fields = [f"project: project-{number % 10}", "role: builder", f"path: src/area-{number % 50}/**"]
            head = "\n".join(fields[: number % 4])
            self.write(f"home/rulebook/rules/rule-{number}.md", f"---\n{head}\n---\nRule number {number}.\n")
        rulebook = open_rulebook(self.home)
        self.assertEqual(1000, len(rulebook.current().rules))
        self.assertEqual((), rulebook.current().problems)
        times = []
        for number in range(200):
            request = Request(f"project-{number % 10}", "builder", "build", (f"src/area-{number % 50}/a.ts",))
            started = time.perf_counter()
            book = rulebook.current()
            done = render(select(book, request), book, 6000, ("rulebook",))
            times.append(time.perf_counter() - started)
            self.assertLessEqual(done.size, 6000)
        # Measured at about 12 ms; the room is for a busy machine.
        self.assertLess(statistics.median(times), 0.15)

    def test_nothing_is_read_again_until_something_changes(self) -> None:
        self.run_cli("add", "Be kind.", "--name", "kind")
        rulebook = open_rulebook(self.home)
        first = rulebook.current()
        with mock.patch("astronous.knowledge.rulebook.loader.read_rulebook") as read:
            self.assertIs(first, rulebook.current())
            read.assert_not_called()


class PathPatternTest(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.shop = self.make_repository()
        self.write("home/rulebook/rules/nowhere.md", "---\npath: nowhere/**\n---\nFor the nowhere folder.\n")
        self.write("home/rulebook/rules/sources.md", "---\npath: src/**\n---\nFor the sources.\n")

    def test_a_path_pattern_that_matches_no_file_is_named_with_the_rule(self) -> None:
        printed = self.run_cli("check", "--folder", str(self.shop))
        self.assertIn(
            "note: rules/nowhere: the path pattern 'nowhere/**' matches no file of the project", printed
        )
        self.assertNotIn("rules/sources:", printed)

    def test_a_rule_of_a_project_is_checked_through_the_repository_of_that_project(self) -> None:
        self.write("home/astronous.yaml", f"projects: {{web-shop: {{repository: {self.shop}}}}}\n")
        self.write("home/rulebook/rules/nowhere.md", "---\nproject: web-shop\npath: nowhere/**\n---\nx\n")
        for arguments in (("check",), ("check", "--project", "web-shop")):
            printed = self.run_cli(*arguments)
            self.assertIn(
                "note: rules/nowhere: the path pattern 'nowhere/**' matches no file of the project", printed
            )
            self.assertNotIn("rules/sources:", printed)

    def test_a_rule_of_a_project_without_a_configuration_uses_the_folder_given(self) -> None:
        self.write("home/rulebook/rules/nowhere.md", "---\nproject: web-shop\npath: nowhere/**\n---\nx\n")
        self.assertIn(
            "note: rules/nowhere: the path pattern 'nowhere/**' matches no file",
            self.run_cli("check", "--folder", str(self.shop)),
        )


if __name__ == "__main__":
    unittest.main()

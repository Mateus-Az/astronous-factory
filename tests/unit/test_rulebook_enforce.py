"""Behavior of enforced rules on a change: what blocks, what passes, and what gives no answer instead of a guess."""

import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from unittest import mock

from astronous.knowledge.rulebook import Book, Change, Report, Request, Rule, Runner, check_change
from astronous.knowledge.rulebook.change import list_files, read_content, whole_tree
from astronous.knowledge.rulebook.enforce import try_rule
from astronous.knowledge.rulebook.model import Check, Scope

RUNNER = Runner(
    command_seconds=20,
    pattern_seconds=1,
    refuse_command=lambda arguments, folder: "",
    mask=lambda text: text.replace("hunter2", "[hidden]"),
)


def enforced(name: str, kind: str, *value: str, **scope: tuple[str, ...]) -> Rule:
    return Rule(name, f"About {name}.", Scope(**scope), check=Check(kind, value))


def allowing(*rules: Rule) -> Book:
    return Book(rules, allowed={rule.key: rule.permission for rule in rules if rule.permission})


def create_junction(target: Path, link: Path) -> None:
    """Link a folder the way any Windows user may, without the privilege a symbolic link needs."""
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


class EnforceCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def write(self, path: str, content: str | bytes) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode() if isinstance(content, str) else content)

    def change(
        self, *paths: str, deleted: Sequence[str] = (), **added: tuple[tuple[int, str], ...]
    ) -> Change:
        lines = {path: added[path.split(".")[0]] for path in paths if path.split(".")[0] in added}
        every = tuple(sorted({*paths, *deleted}))
        return Change(self.root, every, frozenset(deleted), lines, lambda path: read_content(self.root, path))

    def judge(self, book: Book, change: Change, runner: Runner = RUNNER) -> Report:
        return check_change(book, Request(project="web-shop"), change, runner)

    def places(self, report: Report) -> list[tuple[str, str, int | None]]:
        return [(one.rule, one.path, one.line) for one in report.findings]


class PatternTest(EnforceCase):
    def test_a_forbidden_pattern_blocks_new_lines_only_and_says_where_and_what_to_do(self) -> None:
        self.write("a.ts", "debug()\nfine()\ndebug()\n")
        report = self.judge(
            Book((enforced("no-debug", "forbid", "debug"),)), self.change("a.ts", a=((3, "debug()"),))
        )
        self.assertEqual("blocked", report.outcome)
        self.assertEqual([("no-debug", "a.ts", 3)], self.places(report))
        self.assertEqual("About no-debug.", report.findings[0].text)

    def test_a_file_without_a_list_of_new_lines_is_new_from_top_to_bottom(self) -> None:
        self.write("a.ts", "x\r\n debug\x0cdebug\nlast debug")
        report = self.judge(Book((enforced("no-debug", "forbid", "debug$"),)), self.change("a.ts"))
        self.assertEqual([2, 3], [line for _, _, line in self.places(report)])

    def test_a_required_pattern_is_looked_for_in_the_whole_file(self) -> None:
        self.write("a.ts", "License\nrest\n")
        self.write("b.ts", "rest\n")
        self.write("c.png", b"\0\1")
        change = self.change("a.ts", "b.ts", "c.png", deleted=["d.ts"], a=((2, "rest"),))
        report = self.judge(Book((enforced("license", "require", "License"),)), change)
        self.assertEqual([("license", "b.ts", None)], self.places(report))

    def test_a_pattern_of_exponential_time_gives_no_answer_and_the_other_rules_still_judge(self) -> None:
        self.write("a.txt", "a" * 64 + "!\nbad\n")
        book = Book((enforced("slow", "forbid", "(a+)+$"), enforced("bad", "forbid", "bad")))
        started = time.perf_counter()
        report = self.judge(book, self.change("a.txt"), replace(RUNNER, pattern_seconds=0.3))
        self.assertLess(time.perf_counter() - started, 5)
        self.assertEqual([("bad", "a.txt", 2)], self.places(report))
        self.assertIn("takes too long", report.unanswered["slow"])

    def test_a_slow_pattern_alone_is_never_counted_as_passed(self) -> None:
        self.write("a.txt", "a" * 64 + "!")
        book = Book((enforced("slow", "forbid", "(a+)+$"),))
        self.assertEqual(
            "no answer", self.judge(book, self.change("a.txt"), replace(RUNNER, pattern_seconds=0.2)).outcome
        )

    def test_the_project_cannot_replace_the_library_the_matcher_uses(self) -> None:
        self.write("re.py", "raise SystemExit('planted')")
        self.write("json.py", "raise SystemExit('planted')")
        report = self.judge(
            Book((enforced("planted", "forbid", "planted"),)), self.change("re.py", "json.py")
        )
        self.assertEqual(2, len(report.findings))


class ScopeTest(EnforceCase):
    def test_a_rule_judges_only_the_files_and_projects_of_its_scope(self) -> None:
        for path in ("src/a.ts", "docs/a.md"):
            self.write(path, "bad\n")
        book = Book(
            (
                enforced("src", "forbid", "bad", path=("src/**",)),
                enforced("other", "forbid", "ba", project=("other",)),
                replace(enforced("draft", "forbid", "b"), state="draft"),
                replace(enforced("off", "forbid", "a"), state="off"),
            )
        )
        report = self.judge(book, self.change("src/a.ts", "docs/a.md"))
        self.assertEqual([("src", "src/a.ts", 1)], self.places(report))
        self.assertEqual(("src",), report.checked)

    def test_the_more_specific_limit_replaces_the_general_one_file_by_file(self) -> None:
        self.write("src/a.ts", "x\n" * 5)
        self.write("tests/a.ts", "x\n" * 5)
        book = Book(
            (
                enforced("all", "max_size", "3", "lines"),
                enforced("tests", "max_size", "9", "lines", path=("tests/**",)),
            )
        )
        self.assertEqual(
            [("all", "src/a.ts", None)], self.places(self.judge(book, self.change("src/a.ts", "tests/a.ts")))
        )

    def test_a_rule_for_a_role_nobody_named_still_judges(self) -> None:
        self.write("a.ts", "bad")
        book = Book((enforced("role", "forbid", "bad", role=("builder",)),))
        self.assertEqual("blocked", self.judge(book, self.change("a.ts")).outcome)

    def test_a_rule_judges_the_same_file_however_the_system_spells_its_path(self) -> None:
        self.write("src/ui/form.ts", "bad\n")
        book = Book((enforced("ui", "forbid", "bad", path=("src/ui/**",)),))
        for path in ("src/ui/form.ts", str(Path("src/ui/form.ts"))):
            self.assertEqual([("ui", path, 1)], self.places(self.judge(book, self.change(path))))


class FileTest(EnforceCase):
    def test_a_forbidden_path_blocks_even_a_deletion(self) -> None:
        self.write("db/migrations/1.sql", "x")
        book = Book((enforced("frozen", "forbid_path", "db/migrations/**", "*.lock"),))
        report = self.judge(book, self.change("db/migrations/1.sql", "a.ts", deleted=["my.lock"]))
        self.assertEqual(
            [("frozen", "db/migrations/1.sql", None), ("frozen", "my.lock", None)], self.places(report)
        )

    def test_size_limits_count_lines_or_bytes_and_accept_the_limit_itself(self) -> None:
        self.write("a.txt", "x\n" * 10)
        self.write("b.bin", b"\0" * 30)
        for limit, unit, expected in (
            ("10", "lines", []),
            ("9", "lines", ["a.txt"]),
            ("20", "bytes", ["b.bin"]),
            ("30", "bytes", []),
        ):
            with self.subTest(limit=limit, unit=unit):
                report = self.judge(
                    Book((enforced("size", "max_size", limit, unit),)), self.change("a.txt", "b.bin")
                )
                self.assertEqual(expected, [one.path for one in report.findings])

    def test_a_link_is_not_followed(self) -> None:
        self.write("outside/secret.txt", "bad")
        project = self.root / "project"
        project.mkdir()
        (project / "link.txt").symlink_to(self.root / "outside" / "secret.txt")
        (project / "folder").symlink_to(self.root / "outside")
        self.assertIsNone(read_content(project, "link.txt"))
        self.assertIsNone(read_content(project, "folder/secret.txt"))
        self.assertEqual(("link.txt",), list_files(project))

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows has junctions")
    def test_a_junction_is_not_followed(self) -> None:
        self.write("outside/secret.txt", "bad")
        self.write("project/own.txt", "fine")
        project = self.root / "project"
        create_junction(self.root / "outside", project / "folder")
        self.assertIsNone(read_content(project, "folder/secret.txt"))
        self.assertIsNone(read_content(project, str(Path("folder/secret.txt"))))
        self.assertEqual(("own.txt",), list_files(project))

    def test_work_that_edits_the_rules_of_a_trusted_project_is_blocked(self) -> None:
        change = self.change(deleted=[".astronous/rules/a.md"])
        self.assertEqual("passed", self.judge(Book(), change).outcome)
        self.assertEqual("blocked", self.judge(Book(project_has_rules=True), change).outcome)

    def test_the_folder_of_the_rules_is_known_in_any_case_where_the_system_opens_it_so(self) -> None:
        report = self.judge(Book(project_has_rules=True), self.change(deleted=[".Astronous/rules/a.md"]))
        self.assertEqual("blocked" if sys.platform == "win32" else "passed", report.outcome)

    def test_a_file_that_cannot_be_opened_is_not_taken_as_clean(self) -> None:
        self.write("a.ts", "debug")
        change = self.change("a.ts")
        rules = Book((enforced("no-debug", "forbid", "debug"), enforced("small", "max_size", "1", "bytes")))
        with mock.patch.object(Path, "open", side_effect=PermissionError(13, "held")):
            report = self.judge(rules, change)
        self.assertEqual(
            {"no-debug": "a.ts cannot be opened", "small": "a.ts cannot be opened"}, report.unanswered
        )

    def test_an_empty_change_passes(self) -> None:
        self.assertEqual("passed", self.judge(Book((enforced("a", "forbid", "x"),)), self.change()).outcome)


class CommandTest(EnforceCase):
    def python(self, name: str, code: str, **scope: tuple[str, ...]) -> Rule:
        return enforced(name, "command", sys.executable, "-c", code, **scope)

    def test_the_exit_code_decides_and_the_output_is_shown_without_secrets(self) -> None:
        good = self.python("good", "pass")
        bad = self.python("bad", "import os; print('hunter2', os.getcwd()); raise SystemExit(3)")
        report = self.judge(allowing(good, bad), self.change("a.ts"))
        self.assertEqual(["bad"], [one.rule for one in report.findings])
        self.assertIn(f"ended with 3: [hidden] {self.root}", report.findings[0].problem)

    def test_a_command_nobody_allowed_does_not_run_and_is_not_a_pass(self) -> None:
        rule = self.python("new", "open('ran', 'w')")
        report = self.judge(Book((rule,)), self.change("a.ts"))
        self.assertEqual("no answer", report.outcome)
        self.assertIn("allow new", report.unanswered["new"])
        changed = replace(rule, check=Check("command", (sys.executable, "-c", "open('ran', 'w');")))
        self.assertEqual(
            "no answer",
            self.judge(Book((changed,), allowed=allowing(rule).allowed), self.change("a.ts")).outcome,
        )
        self.assertFalse((self.root / "ran").exists())

    def test_the_safety_checks_have_the_last_word(self) -> None:
        rule = self.python("new", "open('ran', 'w')")
        runner = replace(RUNNER, refuse_command=lambda arguments, folder: f"not in {folder}")
        report = self.judge(allowing(rule), self.change("a.ts"), runner)
        self.assertIn(f"not in {self.root}", report.unanswered["new"])
        self.assertFalse((self.root / "ran").exists())

    def test_no_shell_reads_the_arguments(self) -> None:
        rule = enforced(
            "echo", "command", sys.executable, "-c", "import sys; sys.exit(sys.argv[1])", "$(touch ran); `x`"
        )
        report = self.judge(allowing(rule), self.change("a.ts"))
        self.assertIn("$(touch ran); `x`", report.findings[0].problem)
        self.assertFalse((self.root / "ran").exists())

    def test_a_command_past_its_limit_is_killed_with_everything_it_started(self) -> None:
        child = "import time, pathlib; time.sleep(1.5); pathlib.Path('late').touch()"
        code = f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)"
        rule = replace(self.python("slow", code), check=Check("command", (sys.executable, "-c", code), 0.7))
        report = self.judge(allowing(rule), self.change("a.ts"))
        self.assertIn("took longer than 0.7 s", report.unanswered["slow"])
        time.sleep(1.5)
        self.assertFalse((self.root / "late").exists())

    @unittest.skipIf(sys.platform == "win32", "reason: Windows has no POSIX signals")
    def test_a_check_killed_by_the_machine_is_not_the_fault_of_the_work(self) -> None:
        rule = self.python("killed", "import os; os.kill(os.getpid(), 9)")
        report = self.judge(allowing(rule), self.change("a.ts"))
        self.assertEqual(("no answer", ()), (report.outcome, report.findings))
        self.assertIn("signal 9", report.unanswered["killed"])

    def test_a_program_that_does_not_exist_gives_no_answer(self) -> None:
        rule = enforced("gone", "command", "no-such-program-here")
        self.assertIn("could not start", self.judge(allowing(rule), self.change("a.ts")).unanswered["gone"])

    def test_the_environment_of_the_factory_does_not_reach_a_command(self) -> None:
        with unittest.mock.patch.dict("os.environ", {"ASTRONOUS_SECRET": "x"}):
            rule = self.python("env", "import os, sys; sys.exit('ASTRONOUS_SECRET' in os.environ)")
            self.assertEqual("passed", self.judge(allowing(rule), self.change("a.ts")).outcome)

    def test_a_command_runs_only_when_a_file_of_its_scope_changed(self) -> None:
        rule = self.python("ui", "raise SystemExit(1)", path=("ui/**",))
        self.assertEqual("passed", self.judge(allowing(rule), self.change("a.ts")).outcome)


class TryTest(EnforceCase):
    def test_a_draft_is_judged_on_the_whole_project_without_being_turned_on(self) -> None:
        self.write("src/a.ts", "bad\n")
        self.write("docs/a.md", "bad\n")
        rule = replace(enforced("new", "forbid", "bad", path=("src/**",)), state="draft")
        report = try_rule(rule, Book((rule,)), whole_tree(self.root, list_files(self.root)), RUNNER)
        self.assertEqual([("new", "src/a.ts", 1)], self.places(report))


if __name__ == "__main__":
    unittest.main()

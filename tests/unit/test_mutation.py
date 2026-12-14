"""Behavior of the mutation check: pure operators, diff selection, and runs on real temporary repositories."""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from astronous.common import files
from astronous.common.errors import ConfigError, StateError
from astronous.quality import mutation
from astronous.quality.mutation import journal
from astronous.quality.mutation.candidates import AddedLine, parse_added_lines, select_mutations
from astronous.quality.mutation.cli import DEFAULTS_FILE
from astronous.quality.mutation.operators import Mutation, dead_lines, mutate_line, replace_line
from astronous.quality.mutation.process import expand_command
from astronous.quality.mutation.report import MutationResult, Report

SRC = Path(__file__).resolve().parents[2] / "src"
OLD = "def old(value):\n    if value < 1:\n        return 0\n    return value\n"
NEW = (
    "def first_above(items, limit):\n"
    "    for item in items:\n"
    "        if item > limit:\n"
    "            return item\n"
    "        if item == 99:\n"
    "            break\n"
    "    return -1\n"
)
LEAF = "def first_above(items, limit):\n    return items[0] if items[0] > limit else -1\n"
HEAD = 'import sys; sys.path.insert(0, "."); from calc import first_above\n'
WEAK_TEST = HEAD + "assert first_above([5], 2) == 5\n"
STRONG_TEST = (
    WEAK_TEST
    + "assert first_above([1, 2], 5) == -1\n"
    + "assert first_above([3], 3) == -1\n"
    + "assert first_above([99, 200], 150) == -1\n"
)
COMMAND = [sys.executable, "tests/check_calc.py"]


def operators(line: str, syntax: str = "python") -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for operator, text in mutate_line(line, syntax):
        found.setdefault(operator, []).append(text)
    return found


class OperatorTest(unittest.TestCase):
    def test_comparisons_flip_both_ways_and_compound_ones_first(self) -> None:
        self.assertEqual(operators("if a <= b:")["comparison"], ["if a < b:"])
        self.assertEqual(operators("if a >= b:")["comparison"], ["if a > b:"])
        self.assertEqual(operators("x = a == b")["comparison"], ["x = a != b"])
        self.assertEqual(operators("x = a != b")["comparison"], ["x = a == b"])
        self.assertEqual(operators("x = a < b")["comparison"], ["x = a <= b"])

    def test_generics_arrows_and_shifts_are_not_comparisons(self) -> None:
        for line in ("std::vector<int> items;", "auto f() -> int {", "value = a << 2;", "x = b >> 1;"):
            self.assertNotIn("comparison", operators(line, "c_like"), line)

    def test_strings_and_trailing_comments_are_never_mutated(self) -> None:
        self.assertEqual(operators('name = "a == b"  # x == y and z'), {})
        self.assertEqual(operators('log("a && b"); // c || d', "c_like"), {})

    def test_loop_jumps_swap(self) -> None:
        self.assertEqual(operators("break")["loop_jump"], ["continue"])
        self.assertEqual(operators("continue")["loop_jump"], ["break"])

    def test_logic_operators_swap_per_syntax(self) -> None:
        self.assertEqual(operators("if a and b:")["logic"], ["if a or b:"])
        self.assertEqual(operators("if (a || b) {", "c_like")["logic"], ["if (a && b) {"])
        self.assertNotIn("logic", operators("if (a and b) {", "c_like"))

    def test_conditions_are_inverted_in_both_syntaxes(self) -> None:
        self.assertEqual(operators("    if ready:")["invert_condition"], ["    if not (ready):"])
        self.assertEqual(operators("elif a > b:")["invert_condition"], ["elif not (a > b):"])
        self.assertEqual(operators("  if (ready) {", "c_like")["invert_condition"], ["  if (!(ready)) {"])

    def test_condition_with_initializer_is_not_inverted(self) -> None:
        self.assertNotIn("invert_condition", operators("if (auto p = find(); p) {", "c_like"))

    def test_python_return_is_dropped_but_not_the_c_one(self) -> None:
        self.assertEqual(operators("    return value")["drop_return"], ["    pass"])
        self.assertNotIn("drop_return", operators("    return value;", "c_like"))

    def test_booleans_swap_per_syntax(self) -> None:
        self.assertEqual(operators("x = True")["boolean"], ["x = False"])
        self.assertEqual(operators("x = false;", "c_like")["boolean"], ["x = true;"])

    def test_replacing_a_line_keeps_its_own_line_ending(self) -> None:
        mutation_ = Mutation("a.py", 2, "boolean", "x", "y", "y = 1")
        self.assertEqual(replace_line(b"a = 1\r\nx = 2\r\nz = 3\n", mutation_), b"a = 1\r\ny = 1\r\nz = 3\n")
        self.assertEqual(replace_line(b"a\nb", Mutation("a.py", 2, "boolean", "b", "c", "c")), b"a\nc")

    def test_docstrings_and_block_comments_are_dead_lines(self) -> None:
        self.assertEqual(dead_lines('x = 1\n"""\ntext\n"""\ny = 2\n', "python"), {2, 3, 4})
        self.assertEqual(dead_lines("a;\n/* start\nmiddle\n*/ b;\nc;\n", "c_like"), {3, 4})

    def test_lines_of_a_multiline_f_string_are_dead_lines(self) -> None:
        source = 'x = 1\ny = f"""\na == b\n{x}\n"""\nz = 2\n'
        self.assertEqual(dead_lines(source, "python"), {2, 3, 4, 5})


def settings(worktree: Path, state: Path, **overrides: object) -> dict[str, object]:
    base = files.read_yaml(DEFAULTS_FILE)
    return mutation.merge_settings(base, {"worktree": str(worktree), "state_dir": str(state)}, overrides)


class TemporaryRepositoryCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / "state"

    def git(self, repo: Path, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def make_repo(self, changed: dict[str, str], before: dict[str, str] | None = None) -> Path:
        """Commit 1 holds `before`; commit 2 holds `changed`, which is the diff the check reads."""
        repo = Path(tempfile.mkdtemp(dir=self.root))
        self.git(repo, "init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(repo, "config", key, value)
        for batch, message in ((before or {"README": "x\n"}, "base"), (changed, "change")):
            for name, text in batch.items():
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(text)
            self.git(repo, "add", "-A")
            self.git(repo, "commit", "-q", "-m", message)
        return repo

    def calc_repo(self, test: str) -> Path:
        return self.make_repo(
            {"calc.py": OLD + NEW, "tests/check_calc.py": test}, {"calc.py": OLD, "README": "x\n"}
        )

    def run_check(self, repo: Path, **overrides: object) -> mutation.Report:
        config = mutation.build_config(
            settings(repo, self.state, **{"command": COMMAND, **overrides}), os.environ
        )
        return mutation.run(config)

    def assert_untouched(self, repo: Path) -> None:
        self.assertEqual(self.git(repo, "status", "--porcelain"), "")
        self.assertEqual(list(repo.rglob("__pycache__")), [])


class SelectionTest(TemporaryRepositoryCase):
    def test_only_added_lines_of_production_files_are_candidates(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        found = mutation.discover(mutation.build_config(settings(repo, self.state), os.environ))
        self.assertTrue(found)
        self.assertEqual({item.path for item in found}, {"calc.py"})
        self.assertTrue(all(item.line >= 5 for item in found), "a line older than the diff was mutated")

    def test_removed_line_that_looks_like_a_header_does_not_change_the_file(self) -> None:
        diff = (
            "diff --git a/calc.py b/calc.py\n--- a/calc.py\n+++ b/calc.py\n@@ -1,1 +1,1 @@\n"
            "--- gone\n+++ b/evil.py\n"
        )
        added = parse_added_lines(diff, lambda path: path.endswith(".py"))
        self.assertEqual(added, {"calc.py": [AddedLine(1, "++ b/evil.py")]})

    def test_tests_docs_and_unknown_languages_are_left_out(self) -> None:
        repo = self.make_repo(
            {
                "app.py": "x = a == b\n",
                "tests/check.py": "x = a == b\n",
                "docs/guide.py": "x = a == b\n",
                "test_app.py": "x = a == b\n",
                "notes.txt": "x = a == b\n",
            }
        )
        found = mutation.discover(mutation.build_config(settings(repo, self.state), os.environ))
        self.assertEqual({item.path for item in found}, {"app.py"})

    def test_a_user_diff_setting_does_not_hide_the_added_lines(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        self.git(repo, "config", "diff.noprefix", "true")
        found = mutation.discover(mutation.build_config(settings(repo, self.state), os.environ))
        self.assertEqual({item.path for item in found}, {"calc.py"})

    def test_a_symbolic_link_is_never_mutated_through(self) -> None:
        target = "../a==b.c"
        outside = self.root / "a==b.c"
        outside.write_text(target + "\n")
        repo = self.make_repo({"README": "y\n"})
        (repo / "link.c").symlink_to(target)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "-m", "link")
        config = mutation.build_config(settings(repo, self.state, base_ref="HEAD~1"), os.environ)
        self.assertEqual(mutation.discover(config), [])

    def select(self, source: str, line: str, number: int = 1, **overrides: object) -> list[Mutation]:
        config = mutation.build_config(settings(self.root, self.state, **overrides), os.environ)
        return select_mutations({"a.py": [AddedLine(number, line)]}, lambda _path: source, config)

    def test_comment_import_blank_and_print_lines_are_skipped(self) -> None:
        for line in ("# if a == b", "import os == 1", "from a import b == 1", "", "print(a == b)"):
            self.assertEqual(self.select(line, line), [], repr(line))

    def test_a_line_that_changed_since_the_diff_is_skipped(self) -> None:
        self.assertEqual(self.select("x = a == b\n", "x = a != b"), [])
        self.assertEqual(self.select("x = a == b\n", "x = a == b", number=9), [])

    def test_docstring_lines_are_skipped(self) -> None:
        source = 'def f():\n    """\n    a == b\n    """\n'
        self.assertEqual(self.select(source, "    a == b", number=3), [])

    def test_a_mutation_that_no_longer_compiles_is_dropped(self) -> None:
        source = "def f():\n    return (\n        1\n    )\n"
        self.assertEqual(self.select(source, "    return (", number=2), [])

    def test_a_file_that_starts_with_a_byte_order_mark_is_still_mutated(self) -> None:
        found = self.select("\ufeffx = 1\ny = a == b\n", "y = a == b", number=2)
        self.assertEqual([item.operator for item in found], ["comparison"])

    def test_max_mutations_caps_the_list(self) -> None:
        source = "x = a == b and c < d\n"
        self.assertEqual(len(self.select(source, source.strip(), max_mutations=2)), 2)


class RunTest(TemporaryRepositoryCase):
    def test_weak_test_leaves_survivors_on_new_lines_and_the_tree_untouched(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        before = (repo / "calc.py").read_bytes()
        report = self.run_check(repo)
        self.assertEqual(report.verdict, "warning")
        self.assertGreaterEqual(report.count("survived"), 3)
        operators_ = {item.operator for item in report.items if item.status == "survived"}
        self.assertTrue({"comparison", "loop_jump"} <= operators_)
        self.assertEqual((repo / "calc.py").read_bytes(), before)
        self.assert_untouched(repo)

    def test_strong_test_kills_every_mutation(self) -> None:
        report = self.run_check(self.calc_repo(STRONG_TEST))
        self.assertEqual((report.verdict, report.count("survived"), report.tested), ("passed", 0, 7))
        self.assertEqual(report.detection_rate_pct, 100.0)

    def test_max_mutations_one_runs_exactly_one(self) -> None:
        self.assertEqual(self.run_check(self.calc_repo(WEAK_TEST), max_mutations=1).tested, 1)

    def test_list_only_runs_no_command(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        marker = self.root / "ran"
        report = self.run_check(
            repo, command=[sys.executable, "-c", f"open({str(marker)!r}, 'w')"], list_only=True
        )
        self.assertEqual((report.verdict, report.reason), ("skipped", "list_only"))
        self.assertTrue(report.items)
        self.assertEqual({item.status for item in report.items}, {"listed"})
        self.assertFalse(marker.exists())

    def test_without_a_command_it_only_lists(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        config = mutation.build_config(settings(repo, self.state), os.environ)
        self.assertEqual(mutation.run(config).reason, "list_only")

    def test_a_failing_baseline_is_skipped_never_reported_as_killed(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        report = self.run_check(repo, command=[sys.executable, "-c", "raise SystemExit(1)"])
        self.assertEqual((report.verdict, report.reason, report.tested), ("skipped", "baseline_failed", 0))

    def test_a_timeout_counts_as_detected_and_the_file_comes_back(self) -> None:
        slow = HEAD + "import time\nif first_above([5], 5) != -1:\n    time.sleep(30)\n"
        repo = self.make_repo({"calc.py": LEAF, "tests/check_calc.py": slow})
        before = (repo / "calc.py").read_bytes()
        report = self.run_check(repo, max_mutations=1, min_run_timeout_s=0.5, time_limit_s=20)
        self.assertEqual((report.count("timed_out"), report.count("survived")), (1, 0))
        self.assertEqual(report.detection_rate_pct, 100.0)
        self.assertEqual((repo / "calc.py").read_bytes(), before)

    def test_a_timeout_kills_the_children_of_the_command_too(self) -> None:
        marker = self.root / "child.pid"
        spawn = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(marker)!r}, 'w').write(str(child.pid))\n"
        )
        hang = HEAD + spawn + "import time\nif first_above([5], 5) != -1:\n    time.sleep(60)\n"
        repo = self.make_repo({"calc.py": LEAF, "tests/check_calc.py": hang})
        self.run_check(repo, max_mutations=1, min_run_timeout_s=1, time_limit_s=20)
        pid = int(marker.read_text())
        deadline = time.monotonic() + 3
        while Path(f"/proc/{pid}").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        alive = Path(f"/proc/{pid}").exists()
        if alive:
            os.kill(pid, signal.SIGKILL)
        self.assertFalse(alive, "a child of the test command outlived the timeout")

    def test_a_second_run_waits_instead_of_undoing_the_mutation_of_a_live_one(self) -> None:
        marker = self.root / "mutated"
        slow = (
            f"import sys, time\nif '>=' in open('calc.py').read():\n    open({str(marker)!r}, 'w').close()\n"
            "time.sleep(1.5)\n" + HEAD + "assert first_above([5], 5) == -1\n"
        )
        repo = self.make_repo({"calc.py": LEAF, "tests/check_calc.py": slow})
        config = mutation.build_config(
            settings(repo, self.state, command=COMMAND, max_mutations=1, list_only=True), os.environ
        )
        concurrent: list[mutation.Report] = []

        def run_while_the_first_is_mutating() -> None:
            deadline = time.monotonic() + 10
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            concurrent.append(mutation.run(config))

        thread = threading.Thread(target=run_while_the_first_is_mutating)
        thread.start()
        report = self.run_check(repo, max_mutations=1, min_run_timeout_s=10, time_limit_s=30)
        thread.join(timeout=15)
        self.assertEqual((report.count("killed"), report.count("survived")), (1, 0))
        self.assertEqual(concurrent[0].restored, 0)

    def test_the_command_runs_with_bytecode_writing_off(self) -> None:
        record = self.root / "env.txt"
        script = (
            f"import os\nopen({str(record)!r}, 'w').write(os.environ.get('PYTHONDONTWRITEBYTECODE', ''))\n"
        )
        repo = self.make_repo({"calc.py": LEAF, "tests/check_calc.py": script})
        self.run_check(repo, max_mutations=1)
        self.assertEqual(record.read_text(), "1")

    def test_an_exhausted_time_budget_stops_with_a_partial_report(self) -> None:
        ticks = iter(range(0, 1000, 10))
        repo = self.calc_repo(STRONG_TEST)
        config = mutation.build_config(
            settings(repo, self.state, command=COMMAND, time_limit_s=25), os.environ
        )
        report = mutation.run(config, clock=lambda: float(next(ticks)))
        self.assertEqual(report.reason, "partial_budget")
        self.assertLess(report.tested, 7)

    def test_a_heavy_target_skips_compiled_changes_without_running_anything(self) -> None:
        repo = self.make_repo({"core.cpp": "bool same(int a, int b) { return a == b; }\n"})
        marker = self.root / "ran"
        command = [sys.executable, "-c", f"open({str(marker)!r}, 'w')"]
        report = self.run_check(repo, command=command, targets=["render-gpu"])
        self.assertEqual((report.verdict, report.reason), ("skipped", "heavy_target: render-gpu"))
        self.assertFalse(marker.exists())

    def test_a_target_with_too_many_sources_is_heavy(self) -> None:
        repo = self.make_repo({"core.cpp": "bool same(int a, int b) { return a == b; }\n"})
        targets = [{"name": "core-tests", "sources": 26}]
        self.assertEqual(self.run_check(repo, targets=targets).reason, "heavy_target: core-tests")
        small = [{"name": "core-tests", "sources": 25}]
        self.assertNotEqual(self.run_check(repo, targets=small).reason, "heavy_target: core-tests")

    def test_a_heavy_target_still_allows_interpreted_changes(self) -> None:
        report = self.run_check(self.calc_repo(STRONG_TEST), targets=["render-gpu"])
        self.assertEqual(report.verdict, "passed")

    def test_build_failures_are_counted_apart_from_killed_mutations(self) -> None:
        build = "import sys\ntext = open(sys.argv[1]).read()\nif '!=' in text:\n    print('core.cpp:1: error: boom')\n    sys.exit(1)\n"
        repo = self.make_repo({"core.cpp": "if (a == b) {\n", "tests/fake_build.py": build})
        command = [sys.executable, "tests/fake_build.py", "{file}"]
        report = self.run_check(repo, command=command)
        self.assertEqual((report.count("compile_error"), report.count("killed")), (1, 0))
        self.assertEqual(report.detection_rate_pct, 0.0)

    def test_bytecode_never_reaches_the_worktree(self) -> None:
        repo = self.calc_repo(STRONG_TEST)
        self.run_check(repo)
        self.assert_untouched(repo)

    def test_a_dead_run_is_undone_by_the_next_one(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        original = (repo / "calc.py").read_bytes()
        journal.record(self.state, repo.resolve(), "calc.py", original)
        (repo / "calc.py").write_text("garbage")
        report = self.run_check(repo, list_only=True)
        self.assertEqual(report.restored, 1)
        self.assertEqual((repo / "calc.py").read_bytes(), original)
        self.assertFalse(journal.journal_path(self.state, repo.resolve()).exists())

    def test_a_journal_pointing_outside_the_worktree_is_refused(self) -> None:
        repo = self.calc_repo(WEAK_TEST).resolve()
        journal.record(self.state, repo, "../outside.py", b"x")
        with self.assertRaises(StateError):
            journal.recover(self.state, repo)
        self.assertFalse((repo.parent / "outside.py").exists())

    def test_sigterm_during_a_mutation_restores_the_file_and_stops_the_run(self) -> None:
        hang = HEAD + "import time\nif first_above([5], 5) != -1:\n    time.sleep(60)\n"
        repo = self.make_repo({"calc.py": LEAF, "tests/check_calc.py": hang})
        original = (repo / "calc.py").read_bytes()
        request = self.root / "request.yaml"
        files.write_text(request, "min_run_timeout_s: 60\ntime_limit_s: 60\nmax_mutations: 1\n")
        argv = [sys.executable, "-m", "astronous.quality.mutation", "--worktree", str(repo)]
        argv += ["--command", f"{sys.executable} tests/check_calc.py", "--state-dir", str(self.state)]
        argv += ["--input", str(request), "--output-json", str(self.root / "out.json")]
        process = subprocess.Popen(
            argv, env={**os.environ, "PYTHONPATH": str(SRC)}, stdout=subprocess.DEVNULL
        )
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 10
        while (repo / "calc.py").read_bytes() == original and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertNotEqual((repo / "calc.py").read_bytes(), original, "the mutation never started")
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.wait(timeout=10), 143)
        self.assertEqual((repo / "calc.py").read_bytes(), original)


class CommandLineTest(TemporaryRepositoryCase):
    def call(self, repo: Path, *args: str, **environ: str) -> tuple[int, dict[str, object], str]:
        out, err = io.StringIO(), io.StringIO()
        env = {**os.environ, "ASTRONOUS_HOME": str(self.root / "home"), **environ}
        argv = [
            "--worktree",
            str(repo),
            "--state-dir",
            str(self.state),
            "--command",
            " ".join(COMMAND),
            *args,
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mutation.main(argv, env)
        return code, json.loads(out.getvalue() or "{}"), err.getvalue()

    def test_report_mode_exits_zero_and_require_mode_exits_one_on_the_same_survivor(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        reported, first, _ = self.call(repo)
        required, second, _ = self.call(repo, "--mode", "require")
        self.assertEqual((reported, required), (0, 1))
        self.assertEqual(first["survived"], second["survived"])
        self.assertGreater(first["survived"], 0)

    def test_require_mode_exits_zero_when_nothing_survives(self) -> None:
        code, data, _ = self.call(self.calc_repo(STRONG_TEST), "--mode", "require")
        self.assertEqual((code, data["verdict"]), (0, "passed"))

    def test_a_skipped_check_never_blocks_in_require_mode(self) -> None:
        code, data, _ = self.call(self.calc_repo(WEAK_TEST), "--mode", "require", "--list-only")
        self.assertEqual(code, 0)
        self.assertNotEqual(data["verdict"], "error")

    def test_reports_are_written_as_json_and_markdown_with_the_survivor_named(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        json_path, md_path = self.root / "out" / "r.json", self.root / "out" / "r.md"
        self.call(repo, "--output-json", str(json_path), "--output-md", str(md_path))
        stored = json.loads(json_path.read_text())
        self.assertEqual(stored["verdict"], "warning")
        self.assertRegex(md_path.read_text(), r"SURVIVED calc\.py:\d+ \w+: `.+` -> `.+`")

    def test_the_default_report_lands_in_the_state_directory_named_by_the_commit(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        self.call(repo)
        names = [path.name for path in self.state.glob("*.json")]
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^[0-9a-f]{10}\.json$")

    def test_a_flag_beats_the_input_file_which_beats_the_user_configuration(self) -> None:
        repo = self.calc_repo(STRONG_TEST)
        user = self.root / "home" / "config" / "mutation.yaml"
        files.write_text(user, "max_mutations: 5\ntime_limit_s: 30\n")
        request = self.root / "request.yaml"
        files.write_text(request, "max_mutations: 3\n")
        self.assertEqual(self.call(repo)[1]["tested"], 5)
        self.assertEqual(self.call(repo, "--input", str(request))[1]["tested"], 3)
        self.assertEqual(self.call(repo, "--input", str(request), "--max-mutations", "2")[1]["tested"], 2)

    def test_a_missing_worktree_exits_two_and_says_how_to_fix_it(self) -> None:
        code, _, err = self.call(self.root / "nowhere")
        self.assertEqual(code, 2)
        self.assertIn("--worktree", err)

    def test_an_unknown_base_ref_is_an_error_report_and_exit_two(self) -> None:
        code, data, _ = self.call(self.calc_repo(WEAK_TEST), "--base-ref", "no-such-ref")
        self.assertEqual((code, data["verdict"]), (2, "error"))
        self.assertIn("git diff", data["reason"])

    def test_missing_input_file_names_path_instead_of_blaming_worktree(self) -> None:
        missing = self.root / "nope.yaml"
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mutation.main(["--input", str(missing)], {"ASTRONOUS_HOME": str(self.root / "home")})
        self.assertEqual(code, 2)
        self.assertIn(str(missing), err.getvalue())
        self.assertIn("does not exist", err.getvalue())

    def test_non_git_worktree_gives_a_short_actionable_error(self) -> None:
        plain = self.root / "plain"
        plain.mkdir()
        code, data, _ = self.call(plain, "--list-only")
        self.assertEqual((code, data["verdict"]), (2, "error"))
        self.assertIn("not a git worktree", data["reason"])
        self.assertIn("--worktree", data["reason"])


class ConfigurationTest(unittest.TestCase):
    def test_languages_merge_by_name_so_a_user_can_add_one(self) -> None:
        merged = mutation.merge_settings(
            {"languages": {"python": {"syntax": "python"}}},
            {"languages": {"go": {"syntax": "c_like", "extensions": [".go"]}}},
        )
        self.assertEqual(set(merged["languages"]), {"python", "go"})

    def test_a_mode_outside_the_known_ones_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            values = settings(Path(directory), Path(directory), mode="strict")
            with self.assertRaisesRegex(ConfigError, "mode"):
                mutation.build_config(values, os.environ)

    def test_a_base_ref_that_looks_like_a_git_option_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            values = settings(Path(directory), Path(directory), base_ref="--output=/tmp/x")
            with self.assertRaisesRegex(ConfigError, "base_ref"):
                mutation.build_config(values, os.environ)

    def test_a_number_below_its_minimum_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            values = settings(Path(directory), Path(directory), max_mutations=0)
            with self.assertRaisesRegex(ConfigError, "max_mutations"):
                mutation.build_config(values, os.environ)

    def test_the_file_placeholder_is_replaced_in_every_part_of_the_command(self) -> None:
        self.assertEqual(
            expand_command(["run", "{file}", "--only={file}"], "a b.py"), ["run", "a b.py", "--only=a b.py"]
        )


class ReportTest(unittest.TestCase):
    def result(self, status: str) -> MutationResult:
        return MutationResult("a.py", 1, "boolean", "x", "y", status, 0)

    def test_detection_counts_timeouts_and_leaves_build_errors_out(self) -> None:
        items = tuple(self.result(s) for s in ("killed", "timed_out", "survived", "compile_error"))
        self.assertEqual(Report("warning", "", items, 0.1).detection_rate_pct, 66.7)

    def test_a_report_without_valid_mutations_reads_as_fully_detected(self) -> None:
        self.assertEqual(Report("skipped", "x", (), 0.0).detection_rate_pct, 100.0)


class ReviewDefectTest(TemporaryRepositoryCase):
    def test_run_id_with_path_traversal_stays_inside_state_directory(self) -> None:
        repo = self.calc_repo(STRONG_TEST)
        escaped = self.root / "escaped.json"
        for bad_id in ("../escaped", str(self.root / "abs_escaped")):
            out, err = io.StringIO(), io.StringIO()
            env = {**os.environ, "ASTRONOUS_HOME": str(self.root / "home")}
            argv = [
                "--worktree",
                str(repo),
                "--state-dir",
                str(self.state),
                "--list-only",
                "--run-id",
                bad_id,
            ]
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mutation.main(argv, env)
            self.assertEqual(code, 0, err.getvalue())
        self.assertFalse(escaped.exists())
        self.assertFalse((self.root / "abs_escaped.json").exists())
        self.assertTrue(list(self.state.glob("*.json")))

    def test_symlinked_parent_directory_is_never_mutated_outside_worktree(self) -> None:
        outside_dir = self.root / "outside_dir"
        outside_dir.mkdir()
        outside_file = outside_dir / "calc.py"
        outside_file.write_text(LEAF)
        repo = self.make_repo({"sub/calc.py": LEAF, "tests/check_calc.py": "pass\n"})
        (repo / "sub" / "calc.py").unlink()
        (repo / "sub").rmdir()
        (repo / "sub").symlink_to(outside_dir)
        config = mutation.build_config(settings(repo, self.state, command=COMMAND), os.environ)
        self.assertEqual(mutation.discover(config), [])
        self.assertEqual(outside_file.read_text(), LEAF)

    def test_exhausted_budget_with_zero_tested_mutations_is_skipped_not_passed(self) -> None:
        ticks = iter([0.0, 5.0, 20.0, 30.0, 35.0])
        repo = self.calc_repo(STRONG_TEST)
        config = mutation.build_config(
            settings(repo, self.state, command=COMMAND, time_limit_s=25), os.environ
        )
        report = mutation.run(config, clock=lambda: next(ticks))
        self.assertEqual(report.tested, 0)
        self.assertEqual(report.verdict, "skipped")

    def test_baseline_checks_every_distinct_file_command(self) -> None:
        check = "import sys\nsys.exit(0 if sys.argv[1] == 'a.py' else 1)\n"
        repo = self.make_repo({"a.py": "x = a == b\n", "b.py": "y = c == d\n", "tests/check_one.py": check})
        report = self.run_check(repo, command=[sys.executable, "tests/check_one.py", "{file}"])
        self.assertEqual((report.verdict, report.reason, report.tested), ("skipped", "baseline_failed", 0))

    def test_missing_input_file_and_non_mapping_config_exit_two(self) -> None:
        repo = self.calc_repo(STRONG_TEST)
        env = {**os.environ, "ASTRONOUS_HOME": str(self.root / "home")}
        missing = self.root / "does_not_exist.yaml"
        bad_yaml = self.root / "list.yaml"
        bad_yaml.write_text("- item1\n- item2\n")
        for target in (missing, bad_yaml):
            out, err = io.StringIO(), io.StringIO()
            argv = ["--worktree", str(repo), "--state-dir", str(self.state), "--input", str(target)]
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = mutation.main(argv, env)
            self.assertEqual(code, 2, f"expected exit 2 for {target.name}, got {code}: {out.getvalue()}")

    def test_inline_block_comments_triple_quoted_strings_and_string_comment_markers(self) -> None:
        self.assertEqual(operators("int x = 1; /* a == b */", "c_like"), {})
        self.assertEqual(operators("int x = 1; /* start a == b", "c_like"), {})
        self.assertEqual(operators('"""check "a == b" here"""', "python"), {})
        self.assertEqual(
            dead_lines('const char *glob = "/*";\nif (a == b) {\n    return 1;\n}\n', "c_like"), set()
        )
        self.assertEqual(dead_lines("// note /*\nif (a == b) {\n", "c_like"), set())

    def test_clock_going_backwards_does_not_give_negative_duration_or_extra_budget(self) -> None:
        # Step backwards by 500s right after baseline; remaining budget must still expire after 20s total elapsed.
        ticks = iter([1000.0, 1005.0, 1010.0, 500.0, 508.0] + [520.0 + 10.0 * i for i in range(20)])
        repo = self.calc_repo(STRONG_TEST)
        config = mutation.build_config(
            settings(repo, self.state, command=COMMAND, time_limit_s=20), os.environ
        )
        report = mutation.run(config, clock=lambda: next(ticks))
        self.assertGreaterEqual(report.duration_s, 0.0)
        self.assertEqual(report.reason, "partial_budget")
        self.assertLess(report.tested, 7)

    def test_running_mutation_from_a_worker_thread_does_not_crash(self) -> None:
        repo = self.make_repo(
            {"calc.py": LEAF, "tests/check_calc.py": HEAD + "assert first_above([5], 5) == -1\n"}
        )
        config = mutation.build_config(
            settings(repo, self.state, command=COMMAND, max_mutations=1), os.environ
        )
        errors: list[BaseException] = []
        reports: list[mutation.Report] = []

        def worker() -> None:
            try:
                reports.append(mutation.run(config))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=15)
        self.assertEqual(errors, [])
        self.assertEqual(reports[0].verdict, "passed")

    def test_large_command_output_reads_only_tail_and_missing_binary_reports_error(self) -> None:
        import tracemalloc

        from astronous.quality.mutation.process import run_command

        noisy = [sys.executable, "-c", "import sys; sys.stdout.write('x' * (6 * 1024 * 1024) + 'TAIL')"]
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        result = run_command(noisy, self.root, os.environ, 10.0)
        _, peak = tracemalloc.get_traced_memory()
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.output_tail.endswith("TAIL"))
        self.assertLess(peak, 1_500_000)

        repo = self.calc_repo(STRONG_TEST)
        out, err = io.StringIO(), io.StringIO()
        env = {**os.environ, "ASTRONOUS_HOME": str(self.root / "home")}
        argv = [
            "--worktree",
            str(repo),
            "--state-dir",
            str(self.state),
            "--command",
            "no-such-binary-xyz-999",
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mutation.main(argv, env)
        self.assertEqual(code, 2)

    def test_select_mutations_ignores_input_dict_and_line_order(self) -> None:
        sources = {"a.py": "x = a == b\ny = c < d\n", "b.py": "z = e == f\n"}
        config = mutation.build_config(settings(self.root, self.state, max_mutations=2), os.environ)
        ordered = {
            "a.py": [AddedLine(1, "x = a == b"), AddedLine(2, "y = c < d")],
            "b.py": [AddedLine(1, "z = e == f")],
        }
        shuffled = {
            "b.py": [AddedLine(1, "z = e == f")],
            "a.py": [AddedLine(2, "y = c < d"), AddedLine(1, "x = a == b")],
        }
        self.assertEqual(
            select_mutations(ordered, sources.get, config),
            select_mutations(shuffled, sources.get, config),
        )

    def test_corrupt_unresolved_or_symlinked_journal_is_handled_safely(self) -> None:
        repo = self.calc_repo(WEAK_TEST)
        journal.journal_path(self.state, repo.resolve()).parent.mkdir(parents=True, exist_ok=True)
        journal.journal_path(self.state, repo.resolve()).write_text("[1, 2]\n")
        with self.assertRaises(StateError):
            journal.recover(self.state, repo.resolve())
        journal.clear(self.state, repo.resolve())

        original = (repo / "calc.py").read_bytes()
        rel_repo = Path(os.path.relpath(repo, Path.cwd()))
        journal.record(self.state, rel_repo, "calc.py", original)
        (repo / "calc.py").write_bytes(b"mutated")
        self.assertEqual(journal.recover(self.state, rel_repo), 1)
        self.assertEqual((repo / "calc.py").read_bytes(), original)

        other = repo / "other.py"
        other.write_bytes(b"keep-me")
        journal.record(self.state, repo.resolve(), "calc.py", original)
        (repo / "calc.py").unlink()
        (repo / "calc.py").symlink_to(other)
        with self.assertRaises(StateError):
            journal.recover(self.state, repo.resolve())
        self.assertEqual(other.read_bytes(), b"keep-me")

    def test_nan_boolean_and_malformed_config_values_raise_config_error(self) -> None:
        bad_cases: list[dict[str, object]] = [
            {"time_limit_s": float("nan")},
            {"time_limit_s": float("inf")},
            {"max_mutations": True},
            {"targets": [{"name": "core", "sources": "26"}]},
            {"command": "pytest 'unclosed"},
            {"languages": {"go": {"syntax": "c_like", "extensions": ".go"}}},
        ]
        for overrides in bad_cases:
            with self.subTest(overrides), self.assertRaises(ConfigError):
                mutation.build_config(settings(self.root, self.state, **overrides), os.environ)


if __name__ == "__main__":
    unittest.main()

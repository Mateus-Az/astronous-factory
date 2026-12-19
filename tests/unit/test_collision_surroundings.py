"""What must not change or stop the collision check: odd names, Git settings, parallel scans, generated files, scale."""

import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest
from collections import Counter
from dataclasses import replace
from unittest import mock

from astronous.quality import collision
from astronous.quality.collision import cli
from astronous.quality.collision.compare import Classifier, SharedFile
from astronous.quality.collision.git import Git
from astronous.quality.collision.model import BASE, Branch, Collision, Report, Unchecked
from astronous.quality.collision.pieces import Line, Piece
from astronous.quality.collision.source import read_source
from tests.unit import test_collision as shared
from tests.unit.programs_world import NOT_UTF8, possible

SETTINGS = shared.SETTINGS


class OddNameTest(shared.RepositoryTest):
    def test_repeated_entry_that_is_not_utf8_does_not_stop_the_scan(self) -> None:
        for worktree, entries in ((self.a, f"- {NOT_UTF8}\n"), (self.b, f"- other\n- {NOT_UTF8}\n")):
            text = (worktree / shared.CHANGELOG).read_text().replace("# 5\n", f"# 5\n{entries}")
            (worktree / shared.CHANGELOG).write_bytes(text.encode(errors="surrogateescape"))
        report = self.scan()
        self.assertEqual(self.kinds(report), ["duplicate_entry"])
        json.dumps(report.to_dict(), ensure_ascii=False).encode()

    def test_uncommitted_file_with_any_name_is_read(self) -> None:
        for name in possible('"quoted".hpp', "two\nlines.hpp", "return\r", NOT_UTF8, "ü; 'two' &.hpp"):
            with self.subTest(name=name):
                for worktree in (self.a, self.b):
                    self.write(worktree, name, f"int {worktree.name}();\n")
                report = self.scan()
                for worktree in (self.a, self.b):
                    (worktree / name).unlink()
                self.assertEqual((self.kinds(report), report.unchecked), (["git_conflict"], ()))

    def test_repository_whose_path_has_a_colon_or_a_quote_is_read(self) -> None:
        for name in possible("shop:8080", '"shop"', "shop;8080"):
            with self.subTest(name=name):
                moved = self.root / name
                shared.git(self.root, "clone", "-q", str(self.main), str(moved))
                self.edit(moved, "step(7);", "step(70);")
                report = collision.scan([Branch("a", moved)], SETTINGS)
                self.assertEqual(report.unchecked, ())
                self.assertEqual(report.branches["a"].files, (shared.PANEL,))

    def test_branch_named_by_a_folder_inside_its_worktree_is_read_whole(self) -> None:
        self.edit(self.a, "step(7);", "step(70);")
        self.edit(self.b, "step(7);", "step(71);")
        self.write(self.a, "src/new.hpp", "int a();\n")
        branches = [Branch("a", self.a / "src"), Branch("b", self.b / "docs")]
        report = collision.scan(branches, SETTINGS)
        self.assertEqual(report, self.scan())
        self.assertIn("src/new.hpp", report.branches["a"].files)


class SnapshotTest(shared.RepositoryTest):
    def test_file_turned_into_a_folder_is_read_with_its_new_content(self) -> None:
        (self.a / shared.CHANGELOG).unlink()
        self.write(self.a, f"{shared.CHANGELOG}/first.md", "- one\n")
        (self.a / shared.PANEL).chmod(0o755)
        report = self.scan("a")
        self.assertEqual(report.unchecked, ())
        changed = {shared.CHANGELOG, f"{shared.CHANGELOG}/first.md"}
        if sys.platform != "win32":  # Windows keeps no such mode.
            changed.add(shared.PANEL)
        self.assertEqual(set(report.branches["a"].files), changed)


class GitSettingsTest(shared.RepositoryTest):
    def test_git_settings_of_the_user_do_not_change_the_report(self) -> None:
        self.make_opposite_changes()
        expected = self.scan()
        for variables in (
            {"GIT_DIFF_OPTS": "--unified=12"},
            {"GIT_CONFIG_KEY_0": "diff.noprefix", "GIT_CONFIG_VALUE_0": "true"},
            {"GIT_CONFIG_KEY_0": "diff.relative", "GIT_CONFIG_VALUE_0": "true"},
        ):
            with (
                self.subTest(variables=variables),
                mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": str(len(variables) - 1), **variables}),
            ):
                self.assertEqual(self.scan(), expected)

    def test_diff_algorithm_of_the_user_does_not_change_the_report(self) -> None:
        before, after = ["a", "b", "c", "a", "b", "b", "a"], ["c", "b", "a", "b", "a", "c"]
        self.write(self.main, "rows.txt", "\n".join(before) + "\n")
        self.commit(self.main)
        for worktree, rows in ((self.a, after), (self.b, [*before, "z"])):
            shared.git(worktree, "merge", "-q", "main")
            self.write(worktree, "rows.txt", "\n".join(rows) + "\n")
        reports = []
        for algorithm in ("myers", "patience", "histogram", "minimal"):
            shared.git(self.main, "config", "diff.algorithm", algorithm)
            reports.append(self.scan())
        self.assertEqual(reports, [reports[0]] * 4)

    def test_program_named_in_the_settings_of_the_repository_never_runs(self) -> None:
        program, trace = self.root / "watch", self.root / "ran"
        program.write_text(f"#!/bin/sh\ntouch '{trace.as_posix()}'\n", newline="\n")
        program.chmod(0o755)
        shared.git(self.main, "config", "core.fsmonitor", program.as_posix())
        (self.a / shared.PANEL).write_text("int a();\n")
        self.scan("a")
        self.assertFalse(trace.exists())

    def test_split_index_of_the_user_leaves_no_file_in_the_repository(self) -> None:
        shared.git(self.main, "config", "core.splitIndex", "true")
        self.edit(self.a, "step(7);", "step(70);")
        before = sorted((self.main / ".git").rglob("*"))
        self.scan("a")
        self.assertEqual(sorted((self.main / ".git").rglob("*")), before)


class NoticeTest(unittest.TestCase):
    def found(self, *sides: str) -> Collision:
        return Collision("k", "git_conflict", "high", sides, "a.py", "", (), {}, {}, "clash", "talk")  # type: ignore[arg-type]

    def test_branch_names_with_a_plus_do_not_share_a_topic(self) -> None:
        report = Report((self.found("a+b", "c"), self.found("a", "b+c")))
        plan = collision.plan_notices(report, (), "high")
        self.assertEqual({notice.recipients for notice in plan.send}, {("a+b", "c"), ("a", "b+c")})

    def test_solved_notice_closes_even_when_another_pair_could_not_be_checked(self) -> None:
        delivered = collision.plan_notices(
            Report((self.found("a", BASE), self.found("b", BASE))), (), "high"
        ).send
        report = Report(unchecked=(Unchecked(("b", BASE), "git failed"),))
        closed = collision.plan_notices(report, delivered, "high").close
        self.assertEqual([notice.sides for notice in closed], [("a", BASE)])


class ParallelScanTest(shared.RepositoryTest):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.dict(os.environ, {"ASTRONOUS_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_two_scans_at_the_same_time_both_reach_the_stored_report(self) -> None:
        listing = self.root / "branches.json"
        listing.write_text(json.dumps({"a": str(self.a), "b": str(self.b)}))
        command = ["scan", "--branches", str(listing), "--changed"]
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(command[:-1])
        self.write(self.a, "from_a.txt", "a\n")
        self.write(self.b, "from_b.txt", "b\n")
        real, inside = cli.scan, threading.Event()
        other = threading.Thread(target=cli.main, args=([*command, "b"],))

        def slow(*arguments: object) -> Report:
            if not inside.is_set():
                inside.set()
                other.start()
                other.join(0.5)
            return real(*arguments)  # type: ignore[arg-type]

        with mock.patch.object(cli, "scan", slow), contextlib.redirect_stdout(io.StringIO()):
            cli.main([*command, "a"])
            other.join()
        stored = json.loads(cli.report_file().read_text())
        self.assertIn("from_a.txt", stored["branches"]["a"]["files"])
        self.assertIn("from_b.txt", stored["branches"]["b"]["files"])


class SameTextTest(shared.RepositoryTest):
    def test_same_entry_alone_in_two_places_is_not_the_same_change(self) -> None:
        self.edit(self.a, "# 5\n", "# 5\n- feature\n", shared.CHANGELOG)
        self.edit(self.b, "# 50\n", "# 50\n- feature\n", shared.CHANGELOG)
        self.assertEqual(self.kinds(self.scan()), ["duplicate_entry"])


class LargeFileTest(shared.RepositoryTest):
    def test_file_over_the_limit_is_still_compared_by_position(self) -> None:
        self.edit(self.a, "row 9\n", "one\n", shared.GUIDE)
        self.edit(self.b, "row 15\n", "two\n", shared.GUIDE)
        self.assertEqual(self.kinds(self.scan()), ["same_scope"])
        self.assertEqual(
            self.kinds(self.scan(settings=replace(SETTINGS, max_file_bytes=100))), ["same_scope"]
        )


class ScaleTest(shared.RepositoryTest):
    def test_branches_that_only_add_to_a_shared_list_cost_no_git_call_per_pair(self) -> None:
        calls: Counter[str] = Counter()
        real = Git.run

        def count(git: Git, *arguments: str, **options: object) -> str:
            calls[arguments[0]] += 1
            return real(git, *arguments, **options)  # type: ignore[arg-type]

        names = [f"n{number}" for number in range(12)]
        for number, name in enumerate(names):
            self.add_branch(name)
            self.edit(self.root / name, "# 5\n", f"# 5\n- entry {number}\n", shared.CHANGELOG)
        with mock.patch.object(Git, "run", count):
            report = self.scan(*names)
        self.assertEqual((report.collisions, report.unchecked), ((), ()))
        self.assertEqual(calls["merge-tree"], 0)
        self.assertLessEqual(calls["merge-base"], 2 * len(names))

    def test_work_shared_by_two_branches_is_still_their_common_ancestor(self) -> None:
        self.edit(self.a, "step(7);", "step(70);")
        self.commit(self.a)
        shared.git(self.b, "merge", "-q", "work/a")
        self.edit(self.a, "step(70);", "step(700);")
        self.edit(self.b, "level = v;", "level = v + 1;")
        self.assertEqual(self.kinds(self.scan()), ["same_file"])

    def test_generated_text_is_compared_in_a_moment(self) -> None:
        line = "".join(
            f"function f{n}(a){{var c=a.x{n};if(!c.ok){{c.z=0;g(c.z)}}return c}};" for n in range(8_000)
        )
        started = time.process_time()
        for title, text in (
            ("one long line", line),
            ("one long word", "a" * 100_000 + " {"),
            ("comments never closed", "x /* a\n" * 40_000),
        ):
            with self.subTest(title=title):
                source = read_source(text, "bundle.js", SETTINGS)
                piece = Piece("", (), (Line(text, source.code_at(1)),), (1, 1), 1, 1)
                file = SharedFile(
                    "bundle.js", ("a", "b"), (piece,), (replace(piece, added=(Line("g()", "g()"),)),)
                )
                found = Classifier(SETTINGS).classify(file, True)
                self.assertEqual([item.kind for item in found], ["git_conflict"])
        self.assertLess(time.process_time() - started, 3)

    def test_function_rewritten_by_both_sides_is_compared_once_per_piece(self) -> None:
        pieces = [
            tuple(
                Piece("f", (), (Line(name, name),), (number, number), number, number)
                for number in range(offset, 9_000, 3)
            )
            for offset, name in enumerate(("one()", "two()"))
        ]
        started = time.process_time()
        found = Classifier(SETTINGS).classify(SharedFile("a.py", ("a", "b"), *pieces), False)
        self.assertEqual([item.kind for item in found], ["same_scope"])
        self.assertLess(time.process_time() - started, 1)


if __name__ == "__main__":
    unittest.main()

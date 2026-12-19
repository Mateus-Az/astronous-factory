"""Behavior of the collision check, on temporary repositories."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from astronous.common.errors import ConfigError, StateError
from astronous.quality import collision
from astronous.quality.collision.compare import Classifier, SharedFile
from astronous.quality.collision.git import Git
from astronous.quality.collision.model import Branch, Report, Unchecked
from astronous.quality.collision.notices import Notice
from astronous.quality.collision.pieces import Line, Piece, PieceIndex
from astronous.quality.collision.repository import _parse_hunks
from astronous.quality.collision.source import read_source
from astronous.quality.collision.symbols import LineChanges, LineReader, find_opposition
from tests.unit.programs_world import NOT_UTF8, possible

SETTINGS = collision.build_settings()
STEPS = "\n".join(f"    step({number});" for number in range(40))
SOURCE = f"""#include <panel.h>
namespace demo {{
// a comment with a stray brace {{
void Panel::draw(View &view, double elapsed) {{
    const char *text = "}}{{";
    for (int k = 0; k < 3; ++k) {{
        move(k);
    }}
{STEPS}
    finish(view);
}}

Panel::Panel(int n) : total{{n}}, items{{}} {{
    prepare(n);
}}

struct Gauge {{
    int read() const {{ return 1; }}
    void change(int v) {{
        level = v;
    }}
}};
}} // namespace demo
"""
PANEL = "src/panel.cpp"
GUIDE = "docs/user guide ü.md"
CHANGELOG = "CHANGELOG.md"


def git(path: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com", "-c", "commit.gpgsign=false")
    command = ["git", "-C", str(path), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


class RepositoryTest(unittest.TestCase):
    """Two branches, `a` and `b`, each in its worktree."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.main = self.root / "main"
        self.main.mkdir()
        git(self.main, "init", "-q", "-b", "main")
        self.write(self.main, PANEL, SOURCE)
        self.write(self.main, GUIDE, "".join(f"row {number}\n" for number in range(60)))
        self.write(self.main, CHANGELOG, "".join(f"# {number}\n" for number in range(60)))
        self.commit(self.main)
        self.a, self.b = self.add_branch("a"), self.add_branch("b")

    def add_branch(self, name: str) -> Path:
        git(self.main, "worktree", "add", "-q", "-b", f"work/{name}", str(self.root / name))
        return self.root / name

    def write(self, worktree: Path, path: str, text: str) -> None:
        (worktree / path).parent.mkdir(parents=True, exist_ok=True)
        (worktree / path).write_text(text, newline="\n")

    def commit(self, worktree: Path) -> None:
        git(worktree, "add", "-A")
        git(worktree, "commit", "-q", "-m", "change")

    def edit(self, worktree: Path, old: str, new: str, path: str = PANEL) -> None:
        text = (worktree / path).read_text()
        self.assertIn(old, text)
        self.write(worktree, path, text.replace(old, new, 1))

    def make_opposite_changes(self) -> None:
        self.edit(self.a, "    step(2);", "    float *h = view.overlay[0];\n    place(h, 1.f);\n    step(2);")
        self.edit(
            self.b, "    step(30);", "    if (compact) std::fill(&view.overlay[0], end, 0.f);\n    step(30);"
        )

    def scan(self, *names: str, settings: collision.Settings = SETTINGS, **options: object) -> Report:
        branches = [Branch(name, self.root / name) for name in names or ("a", "b")]
        return collision.scan(branches, settings, **options)  # type: ignore[arg-type]

    def kinds(self, report: Report) -> list[str]:
        return [item.kind for item in report.collisions]


class BranchPairTest(RepositoryTest):
    def test_one_branch_clearing_what_the_other_fills_is_an_opposite_change(self) -> None:
        self.make_opposite_changes()
        (found,) = self.scan().collisions
        self.assertEqual((found.kind, found.severity), ("opposite_change", "high"))
        self.assertEqual((found.symbols, found.scope), (("overlay",), "Panel::draw"))
        self.assertIn("b resets `overlay`, which a uses", found.summary)
        self.assertIn("fill", found.evidence["b"])

    def test_removing_what_the_other_branch_starts_to_use_is_an_opposite_change(self) -> None:
        self.edit(self.main, "    step(20);", "    view.shield = power(elapsed);\n    step(20);")
        self.commit(self.main)
        for worktree in (self.a, self.b):
            git(worktree, "merge", "-q", "main")
        self.edit(self.a, "    view.shield = power(elapsed);\n", "")
        self.edit(self.b, "    step(35);", "    bar(view.shield);\n    step(35);")
        (found,) = self.scan().collisions
        self.assertEqual((found.kind, found.symbols), ("opposite_change", ("shield",)))
        self.assertIn("a removes", found.summary)

    def test_inverted_condition_is_an_opposite_change(self) -> None:
        self.edit(self.a, "    step(3);", "    if (view.compact) light(1);\n    step(3);")
        self.edit(self.b, "    step(30);", "    if (!view.compact) light(2);\n    step(30);")
        (found,) = self.scan().collisions
        self.assertEqual((found.kind, found.symbols), ("opposite_change", ("compact",)))

    def test_compatible_edits_far_apart_in_one_function_are_medium(self) -> None:
        self.edit(self.a, "    step(2);", "    light(2);\n    step(2);")
        self.edit(self.b, "    step(30);", "    sound(3);\n    step(30);")
        (found,) = self.scan().collisions
        self.assertEqual((found.kind, found.severity, found.scope), ("same_scope", "medium", "Panel::draw"))

    def test_edits_in_different_functions_are_low(self) -> None:
        self.edit(self.a, "step(2);", "step(200);")
        self.edit(self.b, "level = v;", "level = v + 1;")
        (found,) = self.scan().collisions
        self.assertEqual((found.kind, found.severity), ("same_file", "low"))

    def test_comment_only_edit_does_not_raise_the_severity(self) -> None:
        self.edit(self.a, "    step(2);", "    // slow path\n    step(2);")
        self.edit(self.b, "    step(30);", "    sound(3);\n    step(30);")
        self.assertEqual(self.kinds(self.scan()), ["same_file"])

    def test_same_line_is_a_git_conflict_even_before_the_commit(self) -> None:
        self.edit(self.a, "step(7);", "step(70);")
        self.commit(self.a)
        self.edit(self.b, "step(7);", "step(71);")
        self.assertEqual(self.kinds(self.scan()), ["git_conflict"])
        self.assertEqual(self.kinds(self.scan(settings=replace(SETTINGS, include_uncommitted=False))), [])

    def test_scan_leaves_worktrees_and_repository_untouched(self) -> None:
        self.make_opposite_changes()
        self.write(self.a, "new.cpp", "int a();\n")

        def picture() -> list[tuple[str, int]]:
            return [(str(path), path.stat().st_mtime_ns) for path in sorted(self.root.rglob("*"))]

        before = picture()
        self.scan()
        self.assertEqual(picture(), before)

    def test_identical_change_on_both_sides_is_not_a_collision(self) -> None:
        for worktree in (self.a, self.b):
            self.edit(worktree, "step(7);", "step(70);")
        self.edit(self.a, "row 9\n", "nine\n", GUIDE)
        self.assertEqual(self.kinds(self.scan()), [])

    def test_work_received_from_the_other_branch_is_not_a_collision(self) -> None:
        self.make_opposite_changes()
        self.write(self.a, "data.bin", "\0one")
        self.commit(self.a)
        git(self.b, "checkout", "-q", "--", ".")
        git(self.b, "merge", "-q", "work/a")
        self.edit(self.b, "level = v;", "level = v + 1;")
        self.assertEqual(self.kinds(self.scan()), [])

    def test_work_received_from_the_base_is_not_the_branch_own(self) -> None:
        self.edit(self.a, "step(30);", "step(300);")
        self.commit(self.a)
        git(self.main, "merge", "-q", "work/a")
        self.edit(self.main, "level = v;", "level = v + 1;")
        self.commit(self.main)
        self.edit(self.a, "prepare(n);", "prepare(n + 1);")
        self.commit(self.a)
        git(self.a, "merge", "-q", "main")
        self.edit(self.b, "level = v;", "level = v + 2;")
        self.assertEqual(
            self.kinds(self.scan(settings=replace(SETTINGS, compare_with_base=False))), ["same_file"]
        )

    def test_different_entries_in_an_append_only_file_are_fine(self) -> None:
        self.edit(self.a, "# 5\n", "# 5\n- first feature\n", CHANGELOG)
        self.edit(self.b, "# 5\n", "# 5\n- second feature\n", CHANGELOG)
        self.assertEqual(self.kinds(self.scan()), [])

    def test_same_entry_added_in_two_places_is_reported(self) -> None:
        self.edit(self.a, "# 5\n", "# 5\n- first feature\n", CHANGELOG)
        self.edit(self.b, "# 50\n", "# 50\n- other\n- first feature\n", CHANGELOG)
        (found,) = self.scan().collisions
        self.assertEqual((found.kind, found.symbols), ("duplicate_entry", ("first feature",)))

    def test_path_with_spaces_and_accents_is_kept(self) -> None:
        self.edit(self.a, "row 9\n", "one\n", GUIDE)
        self.edit(self.b, "row 9\n", "two\n", GUIDE)
        self.assertEqual([item.path for item in self.scan().collisions], [GUIDE])

    def test_file_missing_from_a_sparse_worktree_is_not_a_deletion(self) -> None:
        self.edit(self.a, "step(7);", "step(70);")
        (self.b / PANEL).unlink()
        self.assertEqual(self.kinds(self.scan()), [])

    def test_directory_linked_to_shared_files_is_not_an_edit(self) -> None:
        self.edit(self.a, "step(7);", "step(70);")
        shared = self.root / "shared"
        (self.b / "src").rename(shared)
        (self.b / "src").symlink_to(shared)
        self.edit(self.b, "step(7);", "step(71);")
        report = self.scan()
        self.assertEqual((report.collisions, report.unchecked), ((), ()))

    def test_untracked_text_and_binary_files_conflict(self) -> None:
        for worktree, text in ((self.a, "int a();\n"), (self.b, "int b();\n")):
            self.write(worktree, "new.hpp", text)
            self.write(worktree, "image.bin", "\0" + text)
        found = {(item.path, item.kind) for item in self.scan().collisions}
        self.assertEqual(found, {("new.hpp", "git_conflict"), ("image.bin", "git_conflict")})

    def test_blank_line_edit_that_conflicts_in_git_is_reported(self) -> None:
        self.edit(self.a, "}\n\nPanel::Panel", "}\nPanel::Panel")
        self.edit(self.b, "}\n\nPanel::Panel", "}\nint marker = 1;\nPanel::Panel")
        self.assertEqual(self.kinds(self.scan()), ["git_conflict"])

    def test_uncommitted_file_starting_with_quote_is_hashed_literally(self) -> None:
        bad, other = possible('"bad.txt', '"other"', "'bad.txt", "'other'")[:2]
        self.write(self.a, bad, "one\n")
        self.write(self.b, bad, "two\n")
        self.write(self.a, "other", "unrelated\n")
        self.write(self.a, other, "alpha\n")
        self.write(self.b, other, "alpha\n")
        report = self.scan()
        self.assertEqual(report.unchecked, ())
        self.assertEqual({(item.path, item.kind) for item in report.collisions}, {(bad, "git_conflict")})

    def test_typechange_diff_headers_are_not_parsed_as_code_lines(self) -> None:
        diff_lines = [
            "diff --git a/foo.py b/foo.py",
            "deleted file mode 100644",
            "--- a/foo.py",
            "+++ /dev/null",
            "@@ -1,2 +0,0 @@",
            "-x = 1",
            "-y = 2",
            "diff --git a/foo.py b/foo.py",
            "new file mode 120000",
            "--- /dev/null",
            "+++ b/foo.py",
            "@@ -0,0 +1 @@",
            "+target.py",
        ]
        hunks = _parse_hunks(diff_lines)
        self.assertEqual(hunks[0].removed, ("x = 1", "y = 2"))
        self.assertEqual(hunks[0].added, ())
        self.assertEqual(hunks[1].added, ("target.py",))

    def test_oversized_untracked_file_is_not_hashed_into_a_snapshot(self) -> None:
        for worktree, fill in ((self.a, "a"), (self.b, "b")):
            self.write(worktree, "dump.txt", fill * 100)
        report = self.scan(settings=replace(SETTINGS, max_file_bytes=20))
        self.assertEqual((report.collisions, report.unchecked), ((), ()))


class FleetTest(RepositoryTest):
    def test_change_already_in_the_base_collides_with_a_live_branch(self) -> None:
        self.make_opposite_changes()
        self.commit(self.a)
        git(self.main, "merge", "-q", "work/a")
        (found,) = self.scan("b").collisions
        self.assertEqual((found.kind, found.sides), ("opposite_change", ("b", "base")))
        self.assertIn("merge it into your branch", found.advice)
        self.assertEqual(self.kinds(self.scan("b", settings=replace(SETTINGS, compare_with_base=False))), [])

    def test_far_change_of_the_base_in_the_same_function_is_no_news(self) -> None:
        self.edit(self.main, "    step(2);", "    light(2);\n    step(2);")
        self.commit(self.main)
        self.edit(self.b, "    step(30);", "    sound(3);\n    step(30);")
        self.assertEqual(self.kinds(self.scan("b")), ["same_file"])

    def test_unreadable_branch_is_reported_and_the_others_are_compared(self) -> None:
        self.make_opposite_changes()
        report = self.scan("a", "b", "gone")
        self.assertEqual([item.sides for item in report.unchecked], [("gone",)])
        self.assertEqual(self.kinds(report), ["opposite_change"])

    def test_branch_in_the_middle_of_a_merge_is_not_called_clean(self) -> None:
        git_dir = Path(git(self.b, "rev-parse", "--absolute-git-dir").strip())
        (git_dir / "MERGE_HEAD").write_text("0" * 40)
        (item,) = self.scan().unchecked
        self.assertEqual(item.sides, ("b",))
        self.assertIn("MERGE_HEAD", item.reason)

    def test_missing_base_is_not_called_clean(self) -> None:
        report = self.scan(settings=replace(SETTINGS, base_refs=("nowhere",)))
        self.assertEqual([item.sides for item in report.unchecked], [("a",), ("b",)])

    def test_separate_clones_of_one_project_are_not_called_clean(self) -> None:
        git(self.root, "clone", "-q", str(self.main), str(self.root / "clone"))
        for name in ("a", "clone"):
            self.edit(self.root / name, "step(7);", f"step({len(name)});")
        (item,) = self.scan("a", "clone").unchecked
        self.assertIn("separate clones", item.reason)
        again = self.scan("a", "clone", changed=(), previous=self.scan("a", "clone"))
        self.assertEqual(again.unchecked, (item,))

    def test_separate_clones_are_unchecked_regardless_of_branch_name_order(self) -> None:
        git(self.root, "clone", "-q", str(self.main), str(self.root / "older"))
        self.edit(self.main, "row 1\n", "base moved\n", GUIDE)
        self.commit(self.main)
        ahead = self.add_branch("ahead")
        self.edit(ahead, "step(7);", "step(70);")
        self.edit(self.root / "older", "step(7);", "step(71);")
        report = self.scan("ahead", "older", settings=replace(SETTINGS, compare_with_base=False))
        self.assertEqual(len(report.unchecked), 1)
        self.assertIn("separate clones", report.unchecked[0].reason)

    def test_branch_can_be_a_reference_without_a_worktree(self) -> None:
        self.make_opposite_changes()
        self.commit(self.a)
        self.commit(self.b)
        branches = [Branch("a", self.main, "work/a"), Branch("b", self.main, "work/b")]
        self.assertEqual(self.kinds(collision.scan(branches, SETTINGS)), ["opposite_change"])

    def test_order_of_the_branches_does_not_change_the_report(self) -> None:
        self.make_opposite_changes()
        self.assertEqual(self.scan("a", "b"), self.scan("b", "a"))

    def test_repeated_or_reserved_name_is_refused(self) -> None:
        for names in (("a", "a"), ("a", "base")):
            with self.assertRaises(ConfigError):
                self.scan(*names)

    def test_git_hook_environment_does_not_redirect_the_scan(self) -> None:
        self.make_opposite_changes()
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.root / "elsewhere")}):
            self.assertEqual(self.kinds(self.scan()), ["opposite_change"])

    def test_branches_from_unrelated_repositories_are_not_reported_as_separate_clones(self) -> None:
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        self.write(other, PANEL, "void independent() {}\n")
        self.commit(other)
        self.edit(self.a, "step(7);", "step(70);")
        self.edit(other, "independent()", "independent(1)")
        report = self.scan("a", "other")
        self.assertEqual(report.unchecked, ())


class IncrementalScanTest(RepositoryTest):
    def setUp(self) -> None:
        super().setUp()
        self.add_branch("c")
        self.make_opposite_changes()
        self.edit(self.root / "c", "row 9\n", "nine\n", GUIDE)
        self.full = self.scan("a", "b", "c")

    def scan_changed(
        self, *changed: str, names: tuple[str, ...] = ("a", "b", "c")
    ) -> tuple[Report, set[str]]:
        """Scan again and return the report with the worktrees that Git was asked about."""
        visited: set[str] = set()
        run = Git.run

        def record(self_: Git, *arguments: str, **options: object) -> str:
            if arguments[0] == "ls-files":
                visited.add(self_.path.name)
            return run(self_, *arguments, **options)  # type: ignore[arg-type]

        with mock.patch.object(Git, "run", record):
            report = self.scan(*names, changed=changed, previous=self.full)
        return report, visited

    def test_nothing_changed_reads_no_worktree_and_keeps_the_report(self) -> None:
        self.assertEqual(self.scan_changed(), (self.full, set()))

    def test_only_the_changed_branch_and_its_neighbors_are_read(self) -> None:
        self.edit(self.b, ", 0.f);", ", 1.f);")
        report, visited = self.scan_changed("b")
        self.assertEqual(visited, {"a", "b"})
        self.assertEqual(report, self.scan("a", "b", "c"))
        self.assertNotEqual(report, self.full)

    def test_branch_that_left_the_list_leaves_the_report(self) -> None:
        report, _ = self.scan_changed(names=("a", "c"))
        self.assertEqual((self.kinds(report), list(report.branches)), ([], ["a", "c"]))

    def test_base_that_moved_rereads_only_branches_it_touches(self) -> None:
        self.edit(self.main, "row 9\n", "base nine\n", GUIDE)
        self.commit(self.main)
        report, visited = self.scan_changed()
        self.assertEqual(visited, {"c"})
        self.assertEqual(report, self.scan("a", "b", "c"))

    def test_unchecked_branch_is_tried_again(self) -> None:
        mark = Path(git(self.b, "rev-parse", "--absolute-git-dir").strip()) / "MERGE_HEAD"
        mark.write_text("0" * 40)
        broken, _ = self.scan_changed("b")
        self.assertEqual([item.sides for item in broken.unchecked], [("b",)])
        mark.unlink()
        self.full, expected = broken, self.full
        self.assertEqual(self.scan_changed()[0], expected)

    def test_incremental_scan_sees_base_change_to_non_utf8_path(self) -> None:
        odd = "docs/" + possible(f"{NOT_UTF8}.txt", "ü.txt")[0]
        self.write(self.main, odd, "row 1\nrow 2\n")
        self.commit(self.main)
        branch = self.add_branch("odd")
        self.write(branch, odd, "row 1\nbranch\n")
        first = self.scan("odd")
        self.assertEqual(first.collisions, ())
        self.write(self.main, odd, "row 1\nbase\n")
        self.commit(self.main)
        updated = self.scan("odd", changed=(), previous=first)
        self.assertEqual(self.kinds(updated), ["git_conflict"])


class ClassifierTest(unittest.TestCase):
    """Rules that need no repository."""

    def piece(self, number: int, text: str, scope: str = "", removed: str = "") -> Piece:
        gone = (Line(removed, removed),) if removed else ()
        return Piece(scope, gone, (Line(text, text),), (number, number), number - bool(removed), number)

    def classify(
        self, first: Piece, second: Piece, path: str = "notes.txt", conflict: bool = False
    ) -> list[str]:
        file = SharedFile(path, ("a", "b"), (first,), (second,))
        return [item.kind for item in Classifier(SETTINGS).classify(file, conflict)]

    def test_distance_decides_when_no_function_is_known(self) -> None:
        near, far = SETTINGS.near_lines, SETTINGS.near_lines + 1
        self.assertEqual(self.classify(self.piece(10, "x"), self.piece(10 + near, "y")), ["same_scope"])
        self.assertEqual(self.classify(self.piece(10, "x"), self.piece(10 + far, "y")), ["same_file"])

    def test_neighboring_functions_do_not_collide_without_a_conflict(self) -> None:
        pieces = self.piece(10, "x", "f"), self.piece(12, "y", "g")
        self.assertEqual(self.classify(*pieces, path="a.py"), ["same_file"])
        self.assertEqual(self.classify(*pieces, path="a.py", conflict=True), ["git_conflict"])

    def test_rewritten_line_in_an_append_only_file_is_still_a_conflict(self) -> None:
        pieces = self.piece(5, "- one", removed="- old"), self.piece(5, "- two", removed="- old")
        self.assertEqual(self.classify(*pieces, path=CHANGELOG, conflict=True), ["git_conflict"])

    def test_nearest_piece_finds_overlapping_wide_earlier_piece(self) -> None:
        wide = Piece("", (Line("old", "old"),), (), (1, 100), 0, 100)
        small = Piece("", (), (Line("x", "x"),), (20, 20), 20, 20)
        target = Piece("", (), (Line("y", "y"),), (80, 80), 80, 80)
        self.assertEqual(PieceIndex.of((wide, small)).nearest(target), wide)

    def test_git_conflict_in_one_function_does_not_escalate_an_unrelated_function(self) -> None:
        file = SharedFile(
            "a.py",
            ("a", "b"),
            (self.piece(10, "x = 1", "f"), self.piece(100, "p = 1", "g")),
            (self.piece(11, "x = 2", "f"), self.piece(130, "q = 2", "g")),
        )
        by_scope = {item.scope: item.kind for item in Classifier(SETTINGS).classify(file, git_conflict=True)}
        self.assertEqual(by_scope, {"f": "git_conflict", "g": "same_scope"})

    def test_plain_text_files_do_not_report_opposite_changes(self) -> None:
        pieces = self.piece(10, "view.overlay = 0;"), self.piece(12, "use(view.overlay);")
        self.assertEqual(self.classify(*pieces, path="notes.txt"), ["same_scope"])

    def test_piece_index_finds_long_overlapping_pieces(self) -> None:
        wide = Piece("f", (Line("a", "a"),), (), (1, 25), 0, 25)
        point = self.piece(20, "x", "f")
        self.assertEqual(PieceIndex.of((wide,)).within(point, 3), (wide,))


class SourceTest(unittest.TestCase):
    def scope_of(self, text: str, path: str, needle: str) -> str:
        number = next(n for n, line in enumerate(text.split("\n"), 1) if needle in line)
        return read_source(text, path, SETTINGS).scope_at(number)

    def test_brace_languages(self) -> None:
        unbalanced = "void f() {\n#if X\n  if (a) {\n#else\n  if (b) {\n#endif\n    g();\n  }\n}\nvoid h() {\n  k();\n}\n"
        cases = [
            (SOURCE, PANEL, "move(k)", "Panel::draw"),
            (SOURCE, PANEL, "finish(view)", "Panel::draw"),
            (SOURCE, PANEL, "prepare(n)", "Panel::Panel"),
            (SOURCE, PANEL, "return 1", "Gauge::read"),
            (SOURCE, PANEL, "level = v", "Gauge::change"),
            (SOURCE, PANEL, "#include", ""),
            (unbalanced, "x.cpp", "k();", "h"),
            ("func (s *Server) Run() {\n\tserve()\n}\n", "x.go", "serve", "Run"),
            ("impl<'a> Store<'a> {\n    fn get(&self) -> i32 {\n        1\n    }\n}\n", "x.rs", "1", "get"),
            ("const save = async (x) => {\n  send(x)\n}\n", "x.ts", "send", "save"),
            ('describe("cart", () => {\n  run()\n})\n', "x.ts", "run", ""),
            (
                "class A {\n  @Test(expected = B.class)\n  void adds() {\n    run();\n  }\n}\n",
                "A.java",
                "run",
                "A::adds",
            ),
        ]
        for text, path, needle, scope in cases:
            with self.subTest(path=path, needle=needle):
                self.assertEqual(self.scope_of(text, path, needle), scope)

    def test_indented_languages(self) -> None:
        text = 'class A:\n    def f(\n        self,\n    ):\n        """Say\nhello."""\n        a = 1\n\n        return a\nz = 1\n'
        self.assertEqual(
            [self.scope_of(text, "x.py", part) for part in ("a = 1", "return", "z =")], ["A.f", "A.f", ""]
        )

    def test_comments_and_literal_text_are_not_code(self) -> None:
        source = read_source(
            'run("http://x"); // note\n/* a\n b */\ncall("");\n#include <x>\n', "x.cpp", SETTINGS
        )
        self.assertEqual(source.code[:5], ('run("s");', "", "", 'call("");', ""))

    def test_unclosed_raw_strings_are_scanned_in_linear_time(self) -> None:
        text = ('R"(' * 300 + "\n") * 160 + "int x = 1;\n"
        started = time.process_time()
        source = read_source(text, "x.cpp", SETTINGS)
        self.assertLess(time.process_time() - started, 0.2)
        self.assertEqual(source.code[-2], "int x = 1;")


class LineReaderTest(unittest.TestCase):
    def test_lines_that_switch_a_name_off(self) -> None:
        reader = LineReader(SETTINGS.symbols)
        cases = {
            "view.light = 0.f;": {"light"},
            "p->items.clear();": {"items"},
            "slots[2] = nullptr;": {"slots"},
            "self.items = []": {"items"},
            "std::memset(buffer, 0, size_t(9));": {"buffer"},
            "if (compact) menu = false;": {"menu"},
            "else menu = false;": {"menu"},
            "if (compact) return;": {"compact"},
            "float light = 0.f;": set(),
            "bool focus = true, menu = false;": set(),
            "light == 0;": set(),
            "light = 0.5f;": set(),
            'name = "s";': set(),
        }
        for line, names in cases.items():
            with self.subTest(line=line):
                self.assertEqual(reader.reset(line), names)

    def test_names_a_line_uses(self) -> None:
        reader = LineReader(SETTINGS.symbols)
        self.assertEqual(reader.used("view.items.append(total)"), {"items", "total"})
        self.assertEqual(reader.used("[[nodiscard]] bool ready() const;"), {"ready"})
        self.assertEqual(reader.used("std::move(ok)"), set())

    def test_branch_that_already_handles_both_sides_of_a_flag_is_not_opposed(self) -> None:
        reader = LineReader(SETTINGS.symbols)
        first = LineChanges(added=("if (!view.compact) light(2);",), removed=())
        second = LineChanges(
            added=("if (view.compact) light(1);", "if (!view.compact) light(0);"), removed=()
        )
        self.assertIsNone(find_opposition(first, second, reader))


class NoticesTest(RepositoryTest):
    def plan(self, delivered: tuple[collision.Notice, ...] = (), *names: str) -> collision.NoticePlan:
        return collision.plan_notices(self.scan(*names), delivered, SETTINGS.notice_severity)

    def test_notice_goes_once_again_when_the_lines_change_and_closes_when_solved(self) -> None:
        self.make_opposite_changes()
        first = self.plan()
        (notice,) = first.send
        self.assertEqual((notice.recipients, notice.urgent), (("a", "b"), True))
        self.assertIn("resets `overlay`", notice.text)
        self.assertEqual(self.plan(first.send), collision.NoticePlan((), ()))

        self.edit(self.b, "end, 0.f", "middle, 0.f")
        second = self.plan(first.send)
        self.assertEqual([item.topic for item in second.send], [notice.topic])
        self.assertIn("middle", second.send[0].text)

        git(self.b, "checkout", "-q", "--", ".")
        self.assertEqual(self.plan(second.send), collision.NoticePlan((), second.send))

    def test_notice_stays_open_while_a_side_cannot_be_checked(self) -> None:
        self.make_opposite_changes()
        delivered = self.plan().send
        (self.root / "b").rename(self.root / "moved")
        self.assertEqual(self.plan(delivered), collision.NoticePlan((), ()))

    def test_medium_collision_interrupts_nobody_by_default(self) -> None:
        self.edit(self.a, "    step(2);", "    light(2);\n    step(2);")
        self.edit(self.b, "    step(30);", "    sound(3);\n    step(30);")
        self.assertEqual(self.plan().send, ())

    def test_unchecked_base_comparison_does_not_block_other_branches_notices(self) -> None:
        delivered = (
            Notice("collision:a+base:f.cpp", ("a",), ("a", "base"), True, "old", frozenset({"k1"})),
            Notice("collision:b+base:f.cpp", ("b",), ("b", "base"), True, "old", frozenset({"k2"})),
        )
        report = Report(
            collisions=(),
            unchecked=(Unchecked(("b", "base"), "merge-base failed"),),
        )
        plan = collision.plan_notices(report, delivered, SETTINGS.notice_severity)
        self.assertEqual([item.topic for item in plan.close], ["collision:a+base:f.cpp"])

    def test_collision_with_base_notifies_only_the_live_branch(self) -> None:
        self.make_opposite_changes()
        self.commit(self.a)
        git(self.main, "merge", "-q", "work/a")
        (notice,) = self.plan((), "b").send
        self.assertEqual(notice.recipients, ("b",))

    def test_solving_one_of_two_collisions_does_not_resend_the_notice_and_many_are_capped(self) -> None:
        items = tuple(
            collision.Collision(
                key=f"k{n}",
                kind="git_conflict",
                severity="high",
                sides=("a", "b"),
                path=PANEL,
                scope=f"f{n}",
                symbols=(),
                lines={"a": (n, n), "b": (n, n)},
                evidence={"a": f"a{n}", "b": f"b{n}"},
                summary=f"conflict {n}",
                advice="merge",
            )
            for n in range(5)
        )
        first = collision.plan_notices(Report(collisions=items), (), "high")
        self.assertIn("and 1 more in the same file", first.send[0].text)
        self.assertNotIn("conflict 4", first.send[0].text)
        fewer = collision.plan_notices(Report(collisions=items[:4]), first.send, "high")
        self.assertEqual(fewer, collision.NoticePlan((), ()))


class SettingsTest(unittest.TestCase):
    def test_bad_values_are_refused_with_the_name_of_the_key(self) -> None:
        cases = {
            "near_line": 3,
            "near_lines": -1,
            "base_refs": [],
            "ignored_symbols": "(",
            "reserved_words": ["a"],
            "notice_severity": "urgent",
            "append_only": [{"files": ["x"], "entry": "no group"}],
            "languages": [{"suffixes": ".x", "blocks": "tabs", "line_comment": "#"}],
        }
        for key, value in cases.items():
            with self.subTest(key=key), self.assertRaisesRegex(ConfigError, key):
                collision.build_settings({key: value})


class CommandLineTest(RepositoryTest):
    def setUp(self) -> None:
        super().setUp()
        patch = mock.patch.dict(os.environ, {"ASTRONOUS_HOME": str(self.root / "home")})
        patch.start()
        self.addCleanup(patch.stop)
        self.branches = self.root / "branches.json"
        self.branches.write_text(json.dumps({"a": str(self.a), "b": {"path": str(self.b)}}))

    def run_main(self, *arguments: object) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = collision.main([str(argument) for argument in arguments])
        return code, output.getvalue()

    def test_exit_code_tells_clean_from_collision_from_not_checked(self) -> None:
        self.assertEqual(self.run_main("pair", self.a, self.b)[0], 0)
        self.assertEqual(self.run_main("pair", self.a, self.root / "gone")[0], 2)
        self.make_opposite_changes()
        code, output = self.run_main("pair", self.a, self.b)
        self.assertEqual(code, 1)
        self.assertIn("[high] opposite_change: b resets `overlay`", output)

    def test_minimum_severity_decides_what_fails(self) -> None:
        self.edit(self.a, "step(2);", "step(200);")
        self.edit(self.b, "level = v;", "level = v + 1;")
        self.assertEqual(self.run_main("pair", self.a, self.b)[0], 0)
        self.assertEqual(self.run_main("pair", self.a, self.b, "--minimum-severity", "low")[0], 1)

    def test_changed_scan_continues_from_the_stored_report(self) -> None:
        self.make_opposite_changes()
        scan = ("scan", "--branches", self.branches, "--changed")
        self.assertEqual(self.run_main(*scan, "")[0], 1)
        git(self.b, "checkout", "-q", "--", ".")
        self.assertEqual(self.run_main(*scan, "")[0], 1)
        self.assertEqual(self.run_main(*scan, "b")[0], 0)

    def test_errors_exit_with_two_and_say_what_to_fix(self) -> None:
        self.branches.write_text('{"a": 3}')
        code, output = self.run_main("scan", "--branches", self.branches)
        self.assertEqual(code, 2)
        self.assertIn("branch 'a' needs a path", output)
        same_code, same_output = self.run_main("pair", self.a, self.a)
        self.assertEqual(same_code, 2)
        self.assertIn("--name-a", same_output)

    def test_missing_branches_file_names_path_and_what_to_do(self) -> None:
        missing = self.root / "nope.yaml"
        code, output = self.run_main("scan", "--branches", missing)
        self.assertEqual(code, 2)
        self.assertIn(str(missing), output)
        self.assertIn("does not exist", output)

    def test_malformed_stored_report_is_refused(self) -> None:
        with self.assertRaises(StateError):
            Report.from_dict({"collisions": [{}], "unchecked": [], "branches": {}})


class HostileInputTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_git_resolve_uses_end_of_options(self) -> None:
        fake = subprocess.CompletedProcess(["git"], 1, stdout=b"", stderr=b"")
        with mock.patch("astronous.quality.collision.git.run_captured", return_value=fake) as mocked:
            self.assertIsNone(Git(self.root, 5).resolve("--all"))
        self.assertIn("--end-of-options", mocked.call_args.args[0])


if __name__ == "__main__":
    unittest.main()

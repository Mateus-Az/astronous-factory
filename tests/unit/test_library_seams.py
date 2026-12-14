"""Defects found where one library meets another or meets a repository an agent controls."""

import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from astronous.common.files import read_yaml
from astronous.knowledge.lessons import service as lessons_service
from astronous.knowledge.lessons.settings import load_settings as load_lessons_settings
from astronous.knowledge.lessons.store import Store as LessonStore
from astronous.planning.context_pack.model import Lesson as PackLesson
from astronous.planning.context_pack.model import Task as PackTask
from astronous.planning.context_pack.select import applicable_lessons
from astronous.quality.collision import Branch, scan
from astronous.quality.collision import build_settings as build_collision
from astronous.safety.cleanup import git as cleanup_git
from astronous.safety.loop_guard.worktree import fingerprint

NOW = 1_800_000_000.0


def git(folder: Path, *arguments: str) -> None:
    subprocess.run(["git", "-C", str(folder), *arguments], check=True, capture_output=True)


def repository_with_a_watcher(root: Path) -> tuple[Path, Path]:
    """A repository whose own settings name a program for Git to run; return it and the file that program would make."""
    tree = root / "tree"
    tree.mkdir()
    git(tree, "init", "--quiet", "--initial-branch=main")
    (tree / "a.txt").write_text("a\n", encoding="utf-8")
    git(tree, "add", "a.txt")
    git(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--quiet", "-m", "init")
    sentinel = root / "ran"
    git(tree, "config", "core.fsmonitor", f"touch {sentinel}")
    return tree, sentinel


class NoProgramOfTheWatchedRepositoryTest(unittest.TestCase):
    def test_loop_guard_fingerprint_does_not_run_the_program_of_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            tree, sentinel = repository_with_a_watcher(Path(folder))
            fingerprint(tree)
            self.assertFalse(sentinel.exists())

    def test_cleanup_does_not_run_the_program_of_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            tree, sentinel = repository_with_a_watcher(Path(folder))
            cleanup_git.is_dirty(tree)
            self.assertFalse(sentinel.exists())


class LibraryMeetingTest(unittest.TestCase):
    def test_collision_ignores_comment_only_edits(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "repo"
            repo.mkdir()
            git(repo, "init", "--quiet", "--initial-branch=main")
            body = "def first():\n    return 1\n" + ("\n" * 20) + "def second():\n    return 2\n"
            (repo / "app.py").write_text(body, encoding="utf-8")
            git(repo, "add", "app.py")
            identity = ("-c", "user.name=t", "-c", "user.email=t@t")
            git(repo, *identity, "commit", "--quiet", "-m", "base")
            for branch, text in (("b1", "# comment one\n" + body), ("b2", body + "# comment two\n")):
                git(repo, "checkout", "--quiet", "-b", branch, "main")
                (repo / "app.py").write_text(text, encoding="utf-8")
                git(repo, "add", "app.py")
                git(repo, *identity, "commit", "--quiet", "-m", branch)
            settings = replace(build_collision({}), compare_with_base=False)
            report = scan([Branch("b1", repo, ref="b1"), Branch("b2", repo, ref="b2")], settings)
            self.assertEqual(report.collisions, ())

    def test_a_lesson_for_an_environment_matches_whatever_the_case(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = LessonStore(root / "lessons")
            settings = load_lessons_settings(root / "config" / "lessons.yaml")
            record = {
                "title": "Case sensitive FS",
                "symptom": "build fails on macOS",
                "rule": "Use exact casing in imports.",
                "level": "warning",
                "files": ["shop/cart.py"],
                "environments": ["macOS"],
                "source_id": "s-1",
            }
            created = lessons_service.register(store, record, settings, NOW)
            lessons_service.mark(store, created.lesson_id, "active", NOW, None, "verified")
            stored = read_yaml(root / "lessons" / "lessons.yaml")["lessons"][0]
            task = PackTask("cart-total", "Cart", "Fix cart", ("shop/cart.py",))
            picked = applicable_lessons([PackLesson.from_mapping(stored)], task, ["shop/cart.py"], "macOS")
            self.assertEqual([item.id for item in picked], [created.lesson_id])


if __name__ == "__main__":
    unittest.main()

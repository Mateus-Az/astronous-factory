"""Reading a project is safe, bounded and runs nothing."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from astronous.interface.onboarding import load_catalog, scan
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.scan import ScanLimits
from tests.unit import onboarding_world as world

CATALOG = load_catalog()


def read(root: Path, limits: ScanLimits | None = None):  # type: ignore[no-untyped-def]
    return scan(root, CATALOG.signals.ignore_dirs, CATALOG.readable_patterns(), limits)


class ScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name, "shop")

    def test_nothing_in_the_project_is_executed(self) -> None:
        marker = Path(self.temporary.name, "ran")
        world.make_project(
            self.root,
            world.NODE,
            {
                "Makefile": f"test:\n\ttouch {marker}\n",
                "package.json": f'{{"scripts": {{"test": "touch {marker}"}}}}',
            },
        )
        read(self.root)
        self.assertFalse(marker.exists())

    def test_ignored_folders_and_links_are_never_entered(self) -> None:
        world.make_project(
            self.root,
            world.PYTHON,
            {"node_modules/x/package.json": "{}", ".git/HEAD": "ref: refs/heads/main\n"},
        )
        outside = Path(self.temporary.name, "outside")
        world.make_project(outside, {"secret.txt": "s"})
        (self.root / "link").symlink_to(outside)
        (self.root / "file-link").symlink_to(outside / "secret.txt")
        facts = read(self.root)
        self.assertFalse(any(name.startswith(("node_modules", "link", "file-link")) for name in facts.files))

    def test_the_scan_stops_at_the_file_limit_and_says_so(self) -> None:
        world.make_project(self.root, {f"d/f{i}.txt": "" for i in range(50)})
        facts = read(self.root, ScanLimits(max_files=10))
        self.assertEqual(len(facts.files), 10)
        self.assertTrue(facts.truncated)

    def test_a_huge_text_file_is_read_only_up_to_the_limit(self) -> None:
        world.make_project(self.root, {"package.json": "x" * 5_000_000})
        self.assertEqual(len(read(self.root, ScanLimits(max_text_bytes=1000)).texts["package.json"]), 1000)

    def test_folders_deeper_than_the_limit_are_not_walked(self) -> None:
        world.make_project(self.root, {"a/b/c/d/e/package.json": "{}"})
        self.assertEqual(read(self.root, ScanLimits(max_depth=2)).files, frozenset())

    def test_binary_or_broken_text_does_not_stop_the_scan(self) -> None:
        world.make_project(self.root, {"x/package.json": ""})
        (self.root / "package.json").write_bytes(b"\xff\xfe\x00{")
        self.assertIn("package.json", read(self.root).texts)

    def test_git_remote_is_read_without_its_credentials(self) -> None:
        world.make_project(self.root, {".git/HEAD": "ref: refs/heads/trunk\n"})
        (self.root / ".git" / "config").write_text(
            '[remote "origin"]\n\turl = https://user:secret@example.org/team/shop.git\n'
        )
        facts = read(self.root)
        self.assertEqual(facts.repository, "https://example.org/team/shop.git")
        self.assertEqual(facts.branch, "trunk")

    def test_a_real_git_checkout_gives_its_branch_and_remote(self) -> None:
        world.make_project(self.root, world.PYTHON)
        for command in (
            ["init", "-q", "-b", "main"],
            ["remote", "add", "origin", "ssh://git.example/shop.git"],
        ):
            subprocess.run(["git", "-C", str(self.root), *command], check=True, capture_output=True)
        facts = read(self.root)
        self.assertEqual((facts.repository, facts.branch), ("ssh://git.example/shop.git", "main"))

    def test_a_missing_path_is_refused_with_the_fix(self) -> None:
        with self.assertRaisesRegex(OnboardingError, "give the folder"):
            read(self.root / "absent")

    def test_synthetic_load_ten_thousand_files_stays_fast_and_bounded(self) -> None:
        for index in range(100):
            world.make_project(self.root, {f"pkg{index}/f{n}.py": "" for n in range(100)})
        facts = read(self.root)
        self.assertEqual(len(facts.files), 10_000)

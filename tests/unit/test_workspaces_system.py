"""What copies need from the system, the same promise on Windows and on POSIX: links, removal, long paths, variables."""

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import IO, Any
from unittest import mock

from astronous.common.trees import is_link, long_form, remove_tree
from astronous.execution.system import link_folder
from astronous.execution.workspaces.cloning import copy_tree, correct_mentions, find_mentions
from astronous.execution.workspaces.environment import command_environment
from astronous.execution.workspaces.model import Copy, HeldError, State
from astronous.worker.folders import JobFolders
from astronous.worker.workspace import Repository
from tests.unit.workspaces_world import PoolCase, python

DEEP = "/".join(["folder-" + "x" * 50] * 4) + "/" + "f" * 60 + ".txt"


def close_soon(stream: IO[Any]) -> None:
    """Hold a file as a program that is just ending does."""
    threading.Timer(0.3, stream.close).start()


class Trees(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.tree, self.outside = self.home / "tree", self.home / "outside"
        for folder in (self.tree / "library", self.outside):
            folder.mkdir(parents=True)
            (folder / "file").write_text("text")

    def move_copy(self) -> Path:
        """Copy the tree to another place, as a template is copied, after the first place is gone."""
        names, _ = find_mentions(self.tree, str(self.tree))
        template, target = self.home / "template", self.home / "target"
        self.tree.rename(template)
        copy_tree(template, target, shares=False)
        correct_mentions(target, names, str(self.tree), str(target))
        return target

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows spells one path in three ways")
    def test_a_copy_names_its_new_place_in_every_spelling(self) -> None:
        for name, spell in (
            ("plain", str),
            ("slashes", Path.as_posix),
            ("json", lambda path: json.dumps(str(path))),
        ):
            (self.tree / name).write_text(spell(self.tree / "library"), encoding="utf-8")
        target = self.move_copy()
        self.assertEqual((target / "plain").read_text(encoding="utf-8"), str(target / "library"))
        self.assertEqual((target / "slashes").read_text(encoding="utf-8"), (target / "library").as_posix())
        self.assertEqual(json.loads((target / "json").read_text(encoding="utf-8")), str(target / "library"))

    def test_folder_link_leads_to_the_folder_and_goes_without_it(self) -> None:
        link = self.home / "link"
        link_folder(link, self.outside)
        self.assertTrue(is_link(link))
        self.assertEqual((link / "file").read_text(), "text")
        self.assertTrue(remove_tree(link))
        self.assertFalse(is_link(link))
        self.assertTrue((self.outside / "file").exists())

    def test_folder_links_of_a_copy_lead_into_the_copy(self) -> None:
        link_folder(self.tree / "link", self.tree / "library")
        link_folder(self.tree / "library/around", self.tree)
        target = self.move_copy()
        (target / "link/file").write_text("changed")
        self.assertTrue(is_link(target / "link"))
        self.assertEqual((target / "library/around/library/file").read_text(), "changed")
        self.assertEqual((self.home / "template/library/file").read_text(), "text")

    def test_symbolic_link_to_a_folder_that_moved_still_leads_to_a_folder(self) -> None:
        (self.tree / "link").symlink_to(self.tree / "library", target_is_directory=True)
        target = self.move_copy()
        self.assertTrue((target / "link").is_symlink())
        self.assertEqual([path.name for path in (target / "link").iterdir()], ["file"])

    def test_removal_changes_nothing_behind_a_folder_link(self) -> None:
        for folder in (self.tree / "library", self.outside):
            (folder / "file").chmod(0o444)
        link_folder(self.tree / "link", self.outside)
        self.assertTrue(remove_tree(self.tree))
        self.assertFalse(self.tree.exists())
        self.assertEqual((self.outside / "file").stat().st_mode & 0o777, 0o444)

    def test_file_held_for_a_moment_is_removed_when_it_is_free(self) -> None:
        close_soon((self.tree / "library/file").open())
        self.assertTrue(remove_tree(self.tree))

    @unittest.skipUnless(sys.platform == "win32", "reason: other systems remove a file that is open")
    def test_file_that_stays_held_is_reported_as_left(self) -> None:
        pauses = mock.patch("astronous.common.trees.HELD_FILE_PAUSES_S", (0.01,))
        with pauses, (self.tree / "library/file").open():
            self.assertFalse(remove_tree(self.tree))


class Pools(PoolCase):
    def test_record_and_folder_held_for_a_moment_still_change(self) -> None:
        store = self.pool.store
        with store.lock():
            copy, claim = store.add(Copy("", "web-shop", State.READY))
        claim.end()
        record = store.folder(copy.id) / "copy.json"
        close_soon(record.open())
        store.save(Copy(copy.id, "web-shop", State.KEPT, reason="changed"))
        self.assertEqual(store.copies()[0].reason, "changed")
        close_soon(record.open())
        store.discard(store.folder(copy.id))
        self.assertEqual(store.copies(), ())

    @unittest.skipUnless(sys.platform == "win32", "reason: other systems move a folder with an open file")
    def test_copy_that_a_program_still_uses_returns_later_and_stops_no_other(self) -> None:
        used, free = (self.pool.lease(self.ask(holder)) for holder in ("used", "free"))
        with (
            mock.patch("astronous.execution.workspaces.store.HELD_FILE_PAUSES_S", (0.01,)),
            (used.path / "app.txt").open(),
        ):
            with self.assertRaisesRegex(HeldError, "a program still uses"):
                self.pool.release("used")
            self.clock.now += 1000
            self.assertEqual(self.pool.recover().removed, (free.id,))
        self.assertEqual(self.pool.recover().removed, (used.id,))

    def test_every_program_finds_the_temporary_folder_of_the_copy(self) -> None:
        workspace = self.pool.lease(self.ask("job-1"))
        own = workspace.path.parent
        names = ("TMPDIR", "TEMP", "TMP") if sys.platform == "win32" else ("TMPDIR",)
        self.assertEqual({workspace.environment.get(name) for name in names}, {str(own / "tmp")})
        found = subprocess.run(
            python("import tempfile; print(tempfile.gettempdir())"),
            env={**command_environment(self.project), **workspace.environment},
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(Path(found.stdout.strip()).resolve(), own / "tmp")


class PlainCheckouts(PoolCase):
    def test_job_folder_with_a_path_longer_than_260_characters_is_filled_and_removed(self) -> None:
        commit = self.commit({DEEP: "deep"})
        repository = Repository(self.home / "mirror.git", str(self.repository))
        folders = JobFolders(self.home / "jobs")
        folder = folders.create({"key": "job-1", "token": "a", "spec": {}})
        tree = folder.path / "web-shop"
        for _ in range(2):
            repository.check_out(commit, tree)
            self.assertEqual(long_form(tree / DEEP).read_text(), "deep")
        link_folder(folder.path / "tree", tree)
        folders.close(folder)
        self.assertFalse(folder.path.exists())


if __name__ == "__main__":
    unittest.main()

"""Behavior of the rulebook on disk: edits in any editor, the last good version, undo, permissions and two writers."""

import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from astronous.knowledge.rulebook import (
    Author,
    Request,
    RulebookError,
    propose_rule,
    select,
    service,
    with_project_rules,
)
from astronous.knowledge.rulebook.folders import UnreadableError, read_plain
from astronous.knowledge.rulebook.library import Rulebook
from astronous.knowledge.rulebook.model import Book, Problem

ANA = Author("ana", "asked by the team")
SCRIPT = "#!/bin/sh\necho ready\n"
SKILL = "---\nname: tidy\ndescription: Tidy up.\n---\nRun tidy.sh.\n"


class FakeScreen:
    """Calls the word PASSWORD a secret and `rm` a forbidden command."""

    def secrets(self, path: str, content: bytes) -> list[Problem]:
        lines = content.split(b"\n")
        return [
            Problem(f"{path}:{n}", "looks like a secret")
            for n, line in enumerate(lines, 1)
            if b"PASSWORD" in line
        ]

    def command(self, arguments: tuple[str, ...], folder: str) -> str:
        return "it deletes files" if arguments[0] == "rm" else ""


def open_book(home: Path) -> Rulebook:
    return Rulebook(home / "rulebook", home / "state", FakeScreen(), lambda: 1000.0)


def add_many(home: str, prefix: str, count: int) -> None:
    rulebook = open_book(Path(home))
    for number in range(count):
        service.add_rule(rulebook, f"Rule {prefix} {number}.", {}, f"{prefix}-{number}", ANA)


def edit_topic(home: str, fields: list[dict[str, str]]) -> None:
    rulebook = open_book(Path(home))
    for field in fields:
        service.edit_fields(rulebook, "shared", field, None, ANA)


@contextmanager
def frozen_file_clock() -> Iterator[None]:
    """Give every file the same modification and change time, as a coarse file clock does to edits within one tick."""
    tick = time.time_ns()
    scandir = os.scandir

    def stat(entry: os.DirEntry[str], *, follow_symlinks: bool = True) -> SimpleNamespace:
        status = entry.stat(follow_symlinks=follow_symlinks)
        return SimpleNamespace(
            st_ino=status.st_ino,
            st_size=status.st_size,
            st_mode=status.st_mode,
            st_mtime_ns=tick,
            st_ctime_ns=tick,
        )

    @contextmanager
    def frozen(path: str) -> Iterator[list[Any]]:
        with scandir(path) as entries:
            yield [
                SimpleNamespace(
                    path=e.path,
                    name=e.name,
                    is_dir=e.is_dir,
                    is_file=e.is_file,
                    is_symlink=e.is_symlink,
                    stat=lambda follow_symlinks=True, e=e: stat(e, follow_symlinks=follow_symlinks),
                )
                for e in entries
            ]

    with mock.patch("astronous.knowledge.rulebook.folders.os.scandir", frozen):
        yield


def create_junction(target: Path, link: Path) -> None:
    """Link a folder the way any Windows user may, without the privilege a symbolic link needs."""
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


class RulebookCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.rulebook = open_book(self.home)
        self.rules = self.home / "rulebook" / "rules"
        self.skills = self.home / "rulebook" / "skills"

    def write(self, name: str, text: str) -> Path:
        path = self.rules / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def add(self, name: str, text: str = "", **fields: str) -> str:
        return service.add_rule(self.rulebook, text or f"Text of {name}.", fields, name, ANA)

    def write_skill(self, folder: Path, script: str = SCRIPT) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(SKILL, encoding="utf-8")
        (folder / "tidy.sh").write_text(script, encoding="utf-8")
        return folder

    def texts(self) -> dict[str, str]:
        return {rule.name: rule.text for rule in self.rulebook.current().rules}

    def problems(self) -> list[str]:
        return [str(problem) for problem in self.rulebook.current().problems]


class EditingFilesTest(RulebookCase):
    def test_reading_an_empty_rulebook_creates_nothing(self) -> None:
        self.assertEqual(Book(), self.rulebook.current())
        self.assertEqual([], list(self.home.iterdir()))

    def test_a_dropped_file_is_in_use_at_once_without_a_restart(self) -> None:
        self.add("first")
        self.write("dropped", "Dropped.")
        for _ in range(
            3
        ):  # The last readings find nothing new, so only the time of the file tells the next edit.
            self.assertEqual("Dropped.", self.texts()["dropped"])
        self.write("dropped", "Changed.")
        self.assertEqual("Changed.", self.texts()["dropped"])
        self.assertEqual(
            "Changed.", {r.name: r.text for r in open_book(self.home).current().rules}["dropped"]
        )

    def test_a_same_size_edit_within_one_clock_tick_is_still_seen(self) -> None:
        self.write("dropped", "Dropped.")
        with frozen_file_clock():
            for _ in range(
                3
            ):  # The first readings record the new file in the history, which changes its signature.
                self.assertEqual("Dropped.", self.texts()["dropped"])
            self.write("dropped", "Changed.")
            self.assertEqual("Changed.", self.texts()["dropped"])

    def test_a_bad_edit_is_reported_and_the_last_good_version_stays(self) -> None:
        self.write("one", "Good.")
        self.assertEqual({"one": "Good."}, self.texts())
        self.write("one", "---\nroll: builder\n---\nBad.")
        for rulebook in (self.rulebook, open_book(self.home)):
            book = rulebook.current()
            self.assertEqual(["Good."], [rule.text for rule in book.rules])
            self.assertEqual(1, len(book.problems))
            self.assertIn("rules/one.md:2", str(book.problems[0]))
            self.assertIn("the last good version stays in use", str(book.problems[0]))

    def test_a_good_edit_made_by_hand_becomes_the_version_to_go_back_to(self) -> None:
        self.write("one", "First.")
        self.texts()
        self.write("one", "Second.")
        self.texts()
        self.write("one", "---\nbroken")
        self.assertEqual("Second.", self.texts()["one"])

    def test_a_new_file_that_is_bad_is_not_in_use_and_harms_no_other(self) -> None:
        self.add("good")
        self.write("bad", "---\nstate: maybe\n---\nx")
        self.assertEqual(["good"], list(self.texts()))
        self.assertIn("it is not in use", self.problems()[0])

    def test_a_secret_is_refused_on_every_way_in_and_never_stored(self) -> None:
        with self.assertRaisesRegex(RulebookError, "rules/a.md:1: looks like a secret"):
            self.add("a", "Use PASSWORD.")
        self.write("b", "Fine.\nPASSWORD here.")
        self.assertEqual({}, self.texts())
        self.assertIn("rules/b.md:2", self.problems()[0])
        with self.assertRaises(RulebookError):
            propose_rule(self.rulebook, "PASSWORD", {}, "lesson/x", ANA)
        stored = [path for path in (self.home / "state").rglob("*") if path.is_file()]
        self.assertFalse(any(b"PASSWORD" in path.read_bytes() for path in stored))

    def test_a_link_is_never_followed(self) -> None:
        outside = self.home / "outside.md"
        outside.write_text("From outside.", encoding="utf-8")
        self.add("first")
        (self.rules / "linked.md").symlink_to(outside)
        self.write_skill(self.skills / "tidy")
        (self.skills / "tidy" / "more.md").symlink_to(outside)
        self.assertEqual(["first"], list(self.texts()))
        self.assertEqual((), self.rulebook.current().skills)
        self.assertEqual(2, sum("symbolic link" in problem for problem in self.problems()))

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows has junctions")
    def test_a_junction_that_leaves_the_folder_is_never_followed(self) -> None:
        self.add("first")
        outside = self.home / "outside"
        self.write_skill(outside)
        self.write_skill(self.skills / "tidy")
        create_junction(outside, self.skills / "tidy" / "more")
        create_junction(outside, self.skills / "planted")
        self.assertEqual((), self.rulebook.current().skills)
        self.assertIn("symbolic link", "\n".join(self.problems()))
        shutil.move(self.rules, self.home / "elsewhere")
        create_junction(self.home / "elsewhere", self.rules)
        (self.home / "elsewhere" / "planted.md").write_text("Planted.", encoding="utf-8")
        self.assertEqual(["first"], list(self.texts()))

    def test_a_file_replaced_by_a_link_while_it_is_opened_is_refused(self) -> None:
        inside, outside = self.write("one", "Text."), self.home / "outside.md"
        outside.write_text("From outside.", encoding="utf-8")
        open_file = os.open

        def swap_then_open(path: Path, flags: int) -> int:
            inside.unlink()
            inside.symlink_to(outside)
            return open_file(path, flags)

        with mock.patch("os.open", swap_then_open), self.assertRaises(UnreadableError):
            read_plain(inside, "rules/one.md", 1024)

    def test_a_linked_rules_folder_keeps_what_was_in_use(self) -> None:
        self.add("first")
        shutil.move(self.rules, self.home / "elsewhere")
        self.rules.symlink_to(self.home / "elsewhere")
        (self.home / "elsewhere" / "planted.md").write_text("Planted.", encoding="utf-8")
        self.assertEqual(["first"], list(self.texts()))

    def test_devices_large_files_and_odd_entries_are_reported(self) -> None:
        self.add("first")
        if sys.platform != "win32":
            os.mkfifo(self.rules / "pipe.md")
        self.write("large", "x" * 20_000)
        self.write("bad name", "x")
        (self.rules / "folder").mkdir()
        (self.rules / "README.md").write_text("About.", encoding="utf-8")
        (self.rules / ".first.md.swp").write_text("x", encoding="utf-8")
        text = "\n".join(self.problems())
        self.assertEqual(["first"], list(self.texts()))
        expected = ["larger than 16 KB", "not a valid name", "folders are not read"]
        if sys.platform != "win32":
            expected.insert(0, "not a regular file")
        else:
            with self.assertRaisesRegex(UnreadableError, "not a regular file"):
                read_plain(self.rules / "folder", "rules/folder", 1024)
        for words in expected:
            self.assertIn(words, text)
        self.assertNotIn("README", text)

    def test_a_deleted_file_is_gone_and_undo_brings_it_back(self) -> None:
        self.add("one")
        (self.rules / "one.md").unlink()
        self.assertEqual({}, self.texts())
        service.undo(self.rulebook, "one", ANA)
        self.assertEqual("Text of one.", self.texts()["one"])

    def test_a_folder_that_vanished_drops_nothing_and_stops_changes(self) -> None:
        self.add("one")
        shutil.rmtree(self.rules)
        self.assertEqual(["one"], list(self.texts()))
        self.assertIn("this folder is gone", self.problems()[0])
        with self.assertRaisesRegex(RulebookError, "this folder is gone"):
            self.add("two")
        self.rules.mkdir()
        self.assertEqual({}, self.texts())

    @unittest.skipIf(sys.platform != "win32" and os.geteuid() == 0, "reason: admin may write anywhere")
    def test_edits_that_cannot_be_recorded_still_count_and_say_so(self) -> None:
        self.write("one", "Text.")
        if sys.platform == "win32":
            (self.home / "state").write_text("not a folder", encoding="utf-8")
        else:
            (self.home / "state").mkdir(mode=0o500)
        self.assertEqual({"one": "Text."}, self.texts())
        self.assertIn("could not be recorded", self.problems()[0])


class ConflictOnDiskTest(RulebookCase):
    def test_a_command_that_creates_a_conflict_is_refused_and_names_both(self) -> None:
        self.add("one", topic="style")
        with self.assertRaisesRegex(RulebookError, "rules/two and rules/one both rule on topic `style`"):
            self.add("two", topic="style")
        self.assertEqual(["one"], list(self.texts()))
        self.add("two", topic="style", project="web-shop")

    def test_an_edit_by_hand_that_creates_a_conflict_is_not_used(self) -> None:
        self.add("one", topic="style")
        self.add("two")
        self.write("two", "---\ntopic: style\n---\nOther.")
        self.assertEqual("Text of two.", self.texts()["two"])
        self.assertIn("both rule on topic `style`", self.problems()[0])

    def test_two_new_files_in_conflict_are_both_refused_never_one_of_them(self) -> None:
        self.write("one", "---\ntopic: style\n---\nOne.")
        self.write("two", "---\ntopic: style\n---\nTwo.")
        self.write("three", "Three.")
        self.assertEqual(["three"], list(self.texts()))
        self.assertEqual(2, len(self.problems()))

    def test_two_edits_that_only_work_together_are_both_taken(self) -> None:
        self.add("one", topic="style")
        self.add("two", topic="style", project="a")
        self.write("one", "---\ntopic: style\nproject: a\n---\nOne.")
        self.write("two", "---\ntopic: style\n---\nTwo.")
        self.assertEqual({"one": "One.", "two": "Two."}, self.texts())

    def test_turning_on_or_undoing_into_a_conflict_is_refused(self) -> None:
        self.add("one", topic="style")
        service.set_state(self.rulebook, "one", "off", ANA)
        self.add("two", topic="style")
        with self.assertRaisesRegex(RulebookError, "both rule on"):
            service.set_state(self.rulebook, "one", "active", ANA)
        with self.assertRaisesRegex(RulebookError, "both rule on"):
            service.undo(self.rulebook, "one", ANA)


class ChangingTest(RulebookCase):
    def test_a_name_is_made_from_the_sentence_and_never_taken_twice(self) -> None:
        first = service.add_rule(self.rulebook, "Explain the new dependency!", {}, "", ANA)
        second = service.add_rule(self.rulebook, "Explain, the new dependency?", {}, "", ANA)
        self.assertEqual(("rules/explain-new-dependency", "rules/explain-new-dependency-2"), (first, second))
        self.assertEqual("rules/rule", service.add_rule(self.rulebook, "日本", {}, "", ANA))
        with self.assertRaisesRegex(RulebookError, "exists already"):
            self.add("rule")
        for name in ("../x", "a/b", ".x", ""):
            with self.subTest(name=name), self.assertRaises(RulebookError):
                service.add_rule(self.rulebook, "" if not name else "x", {}, name, ANA)

    def test_a_name_in_other_letters_is_taken_where_both_are_one_file(self) -> None:
        service.add_rule(self.rulebook, "Use short names.", {}, "short-names", ANA)
        if sys.platform == "win32":
            with self.assertRaisesRegex(RulebookError, "exists already"):
                service.add_rule(self.rulebook, "Name nothing twice.", {}, "Short-names", ANA)
        else:
            service.add_rule(self.rulebook, "Name nothing twice.", {}, "Short-names", ANA)
        self.assertIn("short-names", {rule.name for rule in self.rulebook.current().rules})

    def test_turning_off_and_on_keeps_the_text_and_comments(self) -> None:
        self.write("one", "---\n# why\nproject: a\n---\nText.\n")
        service.set_state(self.rulebook, "one", "off", ANA)
        self.assertEqual(
            "---\n# why\nproject: a\nstate: off\n---\nText.\n", (self.rules / "one.md").read_text()
        )
        self.assertEqual("off", self.rulebook.current().find("one").state)

    def test_a_new_check_replaces_the_old_one(self) -> None:
        self.add("one", forbid="x")
        service.edit_fields(self.rulebook, "one", {"max_size": "3 lines"}, "Short.", ANA)
        rule = self.rulebook.current().find("one")
        self.assertEqual(("max size 3 lines", "Short."), (str(rule.check), rule.text))  # type: ignore[union-attr]

    def test_a_command_never_writes_over_a_broken_edit(self) -> None:
        self.add("one")
        broken = self.write("one", "---\nstate: maybe\n---\nMy long text.")
        with self.assertRaisesRegex(RulebookError, "state"):
            service.set_state(self.rulebook, "one", "off", ANA)
        self.assertIn("My long text.", broken.read_text())

    def test_undo_of_a_broken_edit_restores_the_good_one_and_keeps_the_text(self) -> None:
        self.add("one")
        self.write("one", "---\nstate: maybe\n---\nMy long text.")
        _, kept = service.undo(self.rulebook, "one", ANA)
        self.assertEqual("Text of one.\n", (self.rules / "one.md").read_text())
        self.assertIn("My long text.", kept[0].read_text())
        self.assertEqual([], self.problems())

    def test_every_change_keeps_who_when_and_why(self) -> None:
        self.add("one")
        self.write("one", "By hand.")
        self.texts()
        entries = self.rulebook.changes("rules/one")
        self.assertEqual(
            [("add", "ana"), ("edited file", "somebody with an editor")], [(e.action, e.who) for e in entries]
        )
        self.assertEqual((1000.0, "asked by the team"), (entries[0].at, entries[0].why))

    def test_undo_walks_back_one_change_at_a_time(self) -> None:
        self.add("one")
        service.set_state(self.rulebook, "one", "off", ANA)
        self.add("two")
        service.undo(self.rulebook, "one", ANA)
        self.assertEqual("active", self.rulebook.current().find("one").state)
        self.assertEqual("add", service.undo(self.rulebook, "", ANA)[0].action)
        self.assertEqual(["one"], list(self.texts()))
        service.undo(self.rulebook, "", ANA)
        self.assertEqual({}, self.texts())
        with self.assertRaisesRegex(RulebookError, "nothing to undo"):
            service.undo(self.rulebook, "", ANA)

    def test_a_torn_or_damaged_journal_line_costs_only_itself(self) -> None:
        self.add("one")
        journal = self.home / "state" / "history.jsonl"
        with journal.open("a", encoding="utf-8") as stream:
            stream.write('{"number": 1, "items": 5}\n[]\n{"number": 2, "wh')
        self.add("two")
        rulebook = open_book(self.home)
        self.assertEqual(["one", "two"], [rule.name for rule in rulebook.current().rules])
        self.assertEqual(3, sum("cannot be read" in str(problem) for problem in rulebook.current().problems))
        json.loads(journal.read_text().splitlines()[-1])
        self.assertEqual(
            "add", rulebook.changes("rules/two")[0].action, "the next change must not join the torn line"
        )

    def test_a_stored_version_that_was_tampered_with_is_never_used(self) -> None:
        self.add("one")
        for content in (self.home / "state" / "contents").iterdir():
            content.write_text("Tampered.", encoding="utf-8")
        self.write("one", "---\nbroken")
        self.assertEqual({}, self.texts())
        self.assertIn("stored version is gone", " ".join(self.problems()))


class ImportTest(RulebookCase):
    def test_a_folder_of_rules_and_skills_is_taken_once_and_undone_as_a_whole(self) -> None:
        source = self.home / "source"
        source.mkdir()
        (source / "one.md").write_text("One.", encoding="utf-8")
        (source / "README.md").write_text("About.", encoding="utf-8")
        self.write_skill(source / "tidy")
        done = service.import_items(self.rulebook, source, False, ANA)
        self.assertEqual(("rules/one", "skills/tidy"), done.added)
        self.assertEqual(done.added, service.import_items(self.rulebook, source, False, ANA).unchanged)
        service.undo(self.rulebook, "", ANA)
        self.assertEqual((), self.rulebook.current().items)
        self.assertFalse((self.skills / "tidy").exists())

    def test_one_bad_file_refuses_the_whole_import(self) -> None:
        source = self.home / "source"
        source.mkdir()
        (source / "one.md").write_text("One.", encoding="utf-8")
        (source / "two.md").write_text("---\nstate: maybe\n---\nx", encoding="utf-8")
        with self.assertRaisesRegex(RulebookError, r"rules/two\.md:2"):
            service.import_items(self.rulebook, source, False, ANA)
        self.assertEqual({}, self.texts())
        (source / "two.md").unlink()
        (source / "three.md").symlink_to(source / "one.md")
        with self.assertRaisesRegex(RulebookError, "symbolic link"):
            service.import_items(self.rulebook, source, False, ANA)

    def test_a_different_version_needs_a_decision(self) -> None:
        source = self.write_skill(self.home / "tidy")
        (source / "extra.md").write_text("Extra.", encoding="utf-8")
        service.import_items(self.rulebook, source, False, ANA)
        (source / "extra.md").unlink()
        with self.assertRaisesRegex(RulebookError, "--replace"):
            service.import_items(self.rulebook, source, False, ANA)
        service.import_items(self.rulebook, source, True, ANA)
        self.assertEqual({"SKILL.md", "tidy.sh"}, {path.name for path in (self.skills / "tidy").iterdir()})

    def test_an_empty_folder_or_one_that_is_not_there_is_refused(self) -> None:
        with self.assertRaisesRegex(RulebookError, "has no rule"):
            service.import_items(self.rulebook, self.home / "nothing", False, ANA)


class PermissionTest(RulebookCase):
    def allowed(self, name: str) -> bool:
        book = self.rulebook.current()
        return book.may_run(book.find(name))

    def test_an_edited_script_needs_a_new_permission_and_the_old_content_does_not(self) -> None:
        folder = self.write_skill(self.skills / "tidy")
        self.assertFalse(self.allowed("tidy"))
        service.allow(self.rulebook, self.rulebook.current().find("tidy"), ANA)
        self.assertTrue(self.allowed("tidy"))
        service.set_state(self.rulebook, "tidy", "off", ANA)
        self.assertTrue(self.allowed("tidy"), "turning a skill off and on does not change its scripts")
        (folder / "tidy.sh").write_text(SCRIPT + "echo more\n", encoding="utf-8")
        self.assertFalse(self.allowed("tidy"))
        (folder / "tidy.sh").write_text(SCRIPT, encoding="utf-8")
        self.assertTrue(self.allowed("tidy"))
        (folder / "helper.py").write_text("x = 1", encoding="utf-8")
        self.assertFalse(self.allowed("tidy"), "a script may load any file beside it")

    def test_undo_takes_a_permission_back(self) -> None:
        self.write_skill(self.skills / "tidy")
        service.allow(self.rulebook, self.rulebook.current().find("tidy"), ANA)
        service.undo(self.rulebook, "tidy", ANA)
        self.assertFalse(self.allowed("tidy"))

    def test_a_command_typed_by_the_person_is_allowed_and_one_from_a_file_is_not(self) -> None:
        service.add_rule(self.rulebook, "Lint.", {"command": ["npm", "run", "lint"]}, "typed", ANA)
        self.assertTrue(self.allowed("typed"))
        self.write("file", "---\ncommand: [npm, test]\n---\nTest.")
        self.assertFalse(self.allowed("file"))
        with self.assertRaisesRegex(RulebookError, "allow file"):
            service.set_state(self.rulebook, "file", "active", ANA)
        service.edit_fields(self.rulebook, "typed", {"project": "web-shop"}, None, ANA)
        self.assertFalse(self.allowed("typed"), "the same command in another scope is another decision")

    def test_a_command_the_safety_checks_forbid_never_gets_in(self) -> None:
        with self.assertRaisesRegex(RulebookError, "safety checks refuse its command: it deletes files"):
            service.add_rule(self.rulebook, "Clean.", {"command": ["rm", "-r", "x"]}, "clean", ANA)

    def test_nothing_to_run_is_nothing_to_allow(self) -> None:
        self.add("one")
        with self.assertRaisesRegex(RulebookError, "nothing to run"):
            service.allow(self.rulebook, self.rulebook.current().find("one"), ANA)


class ProposalTest(RulebookCase):
    def test_a_proposal_is_a_draft_no_agent_receives(self) -> None:
        key = propose_rule(
            self.rulebook, "Free the disk first.", {"role": "builder", "state": "active"}, "lesson/disk", ANA
        )
        book = self.rulebook.current()
        self.assertEqual("draft", book.find(key or "").state)
        self.assertEqual((), select(book, Request(role="builder")).chosen)

    def test_a_refused_proposal_never_comes_back(self) -> None:
        propose_rule(self.rulebook, "Free the disk first.", {}, "lesson/disk", ANA)
        service.undo(self.rulebook, "", ANA)
        self.assertIsNone(propose_rule(self.rulebook, "Free the disk now.", {}, "lesson/disk", ANA))
        self.assertEqual({}, self.texts())
        with self.assertRaises(RulebookError):
            propose_rule(self.rulebook, "x", {}, "", ANA)


class ProjectRulesTest(RulebookCase):
    def setUp(self) -> None:
        super().setUp()
        self.project = self.home / "web-shop"
        rules = self.project / ".astronous" / "rules"
        rules.mkdir(parents=True)
        (rules / "theirs.md").write_text("---\nproject: other\n---\nTheirs.", encoding="utf-8")
        (rules / "broken.md").write_text("---\nstate: maybe\n---\nx", encoding="utf-8")

    def book(self, is_trusted: bool) -> Book:
        current = self.rulebook.current()
        return with_project_rules(self.rulebook, current, "web-shop", self.project, is_trusted)

    def test_files_of_the_project_are_ignored_until_the_person_trusts_it(self) -> None:
        book = self.book(is_trusted=False)
        self.assertEqual((), book.items)
        self.assertIn("trusted_projects", str(book.problems[0]))

    def test_a_trusted_project_speaks_only_for_itself(self) -> None:
        book = self.book(is_trusted=True)
        self.assertEqual([("web-shop",)], [rule.scope.project for rule in book.rules])
        self.assertIn("web-shop/.astronous/rules/broken.md:2", str(book.problems[0]))
        self.assertTrue(book.project_has_rules)

    def test_a_link_in_place_of_the_folder_is_not_followed(self) -> None:
        shutil.move(self.project / ".astronous", self.home / "planted")
        (self.project / ".astronous").symlink_to(self.home / "planted")
        self.assertEqual((), self.book(is_trusted=True).items)


class TwoWritersTest(RulebookCase):
    def start(self, target: object, *arguments: tuple[object, ...]) -> None:
        context = multiprocessing.get_context("spawn")
        processes = [context.Process(target=target, args=(str(self.home), *each)) for each in arguments]  # type: ignore[arg-type]
        for process in processes:
            process.start()
        for process in processes:
            process.join(60)
            self.assertEqual(0, process.exitcode)

    def test_no_change_of_two_processes_is_lost(self) -> None:
        self.add("shared")
        self.start(add_many, ("left", 15), ("right", 15))
        self.assertEqual(31, len(self.texts()))
        entries = self.rulebook.changes()
        self.assertEqual(list(range(1, 32)), [entry.number for entry in entries])

    def test_two_processes_that_edit_one_rule_keep_both_fields(self) -> None:
        self.add("shared")
        self.start(
            edit_topic, ([{"topic": f"t{n}"} for n in range(10)],), ([{"role": f"r{n}"} for n in range(10)],)
        )
        rule = self.rulebook.current().find("shared")
        self.assertEqual(("t9", ("r9",)), (rule.topic, rule.scope.role))  # type: ignore[union-attr]

    def test_an_editor_that_was_overtaken_does_not_overwrite(self) -> None:
        self.add("one")
        before = {"rules/one.md": (self.rules / "one.md").read_bytes()}
        service.set_state(self.rulebook, "one", "off", ANA)
        with self.assertRaisesRegex(RulebookError, "changed while you were editing"):
            service.replace_text(self.rulebook, "rules/one", before, {"rules/one.md": b"Mine."}, ANA)

    def hold(self, path: Path) -> None:
        """Keep a file open for a moment, as a reader in another process does."""
        stream = path.open("rb")
        timer = threading.Timer(0.3, stream.close)
        self.addCleanup(timer.join)
        timer.start()

    def test_a_rule_that_somebody_is_reading_can_be_replaced_set_aside_and_deleted(self) -> None:
        self.add("one")
        path = self.rules / "one.md"
        self.hold(path)
        service.edit_fields(self.rulebook, "one", {}, "Replaced.", ANA)
        self.assertEqual({"one": "Replaced."}, self.texts())
        path.write_text("---\nroll: x\n---\nBroken.", encoding="utf-8")
        self.hold(path)
        _, kept = service.undo(self.rulebook, "one", ANA)
        self.assertEqual(1, len(kept))
        self.assertEqual({"one": "Replaced."}, self.texts())
        self.add("two")
        self.hold(self.rules / "two.md")
        service.undo(self.rulebook, "two", ANA)
        self.assertEqual({"one": "Replaced."}, self.texts())

    def test_a_rule_saved_while_it_is_opened_is_read_and_not_reported(self) -> None:
        path, open_file = self.write("one", "Old."), os.open
        newer = [self.write("newer", "New.")]

        def save_then_open(target: Path, flags: int) -> int:
            while newer:
                newer.pop().replace(path)
            return open_file(target, flags)

        with mock.patch("os.open", save_then_open):
            self.assertEqual(b"New.", read_plain(path, "rules/one.md", 1024))

    def test_readers_never_see_a_missing_or_half_written_rule(self) -> None:
        self.add("one")
        seen: set[int] = set()
        done = threading.Event()

        def read() -> None:
            reader = open_book(self.home)
            while not done.is_set():
                book = reader.current()
                seen.add(len(book.rules))
                if book.problems:
                    seen.add(-1)

        thread = threading.Thread(target=read)
        thread.start()
        for number in range(40):
            service.edit_fields(self.rulebook, "one", {}, f"Text {number}. " * 200, ANA)
        done.set()
        thread.join()
        self.assertEqual({1}, seen)
        self.assertEqual(
            41, len(self.rulebook.changes()), "a reader must not take a command for an edit by hand"
        )


if __name__ == "__main__":
    unittest.main()

"""Who can reach a file, and two processes on one state file."""

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from astronous.cli.scaffold import create_home
from astronous.common.access import Entry, make_private, outsiders, remedy_if_exposed
from astronous.common.files import read_json
from astronous.interface.onboarding import add_to_file
from tests.unit.test_onboarding_write import MACHINE, proposal_in

WINDOWS = sys.platform == "win32"
SOURCE = Path(__file__).parents[2] / "src"
EVERYONE, USERS = "*S-1-1-0", "*S-1-5-32-545"
ME, SYSTEM, OTHER = "S-1-5-21-1-1001", "S-1-5-18", "S-1-5-21-1-1002"
READ, READ_ATTRIBUTES, SYNCHRONIZE = 0x1, 0x80, 0x100000
ALLOW, DENY, ALLOW_OBJECT, INHERIT_ONLY = 0, 1, 5, 0x8
WRITER = """
import sys
from pathlib import Path
from astronous.common.files import write_json
for number in range(1, 301):
    write_json(Path(sys.argv[1]), {"first": number, "filler": "x" * 100_000, "last": number})
"""


def grant(path: Path, rule: str) -> None:
    subprocess.run(["icacls", str(path), "/grant", rule], check=True, capture_output=True)


def let_everyone_read(path: Path) -> None:
    if WINDOWS:
        grant(path, f"{EVERYONE}:R")
    else:
        path.chmod(0o644)


def follow(remedy: str) -> None:
    """Run the command a message told a person to run."""
    subprocess.run(remedy if WINDOWS else shlex.split(remedy), check=True, capture_output=True)


class OutsidersTest(unittest.TestCase):
    def found(self, *entries: Entry, owner: str = ME) -> tuple[str, ...]:
        return outsiders(entries, owner, (ME, SYSTEM))

    def test_an_account_that_may_read_and_is_not_trusted_is_named(self) -> None:
        entries = Entry(ALLOW, 0, READ, OTHER), Entry(ALLOW, 0, READ, ME), Entry(ALLOW, 0, READ, SYSTEM)
        self.assertEqual(self.found(*entries), (OTHER,))

    def test_entries_that_give_no_access_to_this_file_are_ignored(self) -> None:
        entries = (
            Entry(DENY, 0, READ, OTHER),
            Entry(ALLOW, INHERIT_ONLY, READ, OTHER),
            Entry(ALLOW, 0, READ_ATTRIBUTES | SYNCHRONIZE, OTHER),
        )
        self.assertEqual(self.found(*entries), ())

    def test_rights_of_the_owner_count_as_the_account_that_owns_the_file(self) -> None:
        entry = Entry(ALLOW, 0, READ, "S-1-3-4")
        self.assertEqual((self.found(entry), self.found(entry, owner=OTHER)), ((), (OTHER,)))

    def test_a_grant_in_a_layout_that_is_not_read_counts_as_an_outsider(self) -> None:
        self.assertEqual(self.found(Entry(ALLOW_OBJECT, 0, READ, "")), ("an unknown account",))


class PrivateFileTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.secret = self.root / "token"
        self.secret.write_text("value", encoding="utf-8")

    def test_a_file_made_private_stays_readable_by_its_owner(self) -> None:
        let_everyone_read(self.secret)
        self.assertTrue(remedy_if_exposed(self.secret))
        make_private(self.secret)
        self.assertEqual(remedy_if_exposed(self.secret), "")
        self.assertEqual(self.secret.read_text(encoding="utf-8"), "value")

    def test_the_command_it_names_makes_the_file_private(self) -> None:
        let_everyone_read(self.secret)
        follow(remedy_if_exposed(self.secret))
        self.assertEqual(remedy_if_exposed(self.secret), "")

    @unittest.skipUnless(WINDOWS, "reason: access lists are how Windows says who can read")
    def test_a_right_that_comes_from_the_folder_is_seen(self) -> None:
        shared = self.root / "shared"
        shared.mkdir()
        grant(shared, f"{USERS}:(OI)(CI)R")
        (shared / "token").write_text("value", encoding="utf-8")
        remedy = remedy_if_exposed(shared / "token")
        self.assertIn(USERS, remedy)
        follow(remedy)
        self.assertEqual(remedy_if_exposed(shared / "token"), "")


class NewSecretsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.folder = self.root / "home" / "secrets"
        self.folder.mkdir(parents=True)
        if WINDOWS:
            grant(self.folder, f"{USERS}:(OI)(CI)R")
        else:
            self.folder.chmod(0o755)

    def assert_private(self) -> None:
        for name in ("worker", "operator"):
            self.assertEqual(remedy_if_exposed(self.folder / name), "")

    def test_init_writes_private_secrets_in_a_folder_that_others_read(self) -> None:
        create_home(self.folder.parent)
        self.assert_private()

    def test_add_writes_private_secrets_in_a_folder_that_others_read(self) -> None:
        config = self.folder.parent / "astronous.yaml"
        add_to_file(config, proposal_in(self.root, "shop"), MACHINE, lambda path: None)
        self.assert_private()


class TwoProcessesTest(unittest.TestCase):
    def test_a_reader_never_sees_half_of_what_another_process_writes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            command = [sys.executable, "-c", WRITER, str(state)]
            environment = {**os.environ, "PYTHONPATH": str(SOURCE)}
            writer = subprocess.Popen(command, env=environment, stderr=subprocess.PIPE)
            seen = set()
            try:
                while writer.poll() is None:
                    value = read_json(state)
                    if value is not None:
                        self.assertEqual((value["first"], len(value["filler"])), (value["last"], 100_000))
                        seen.add(value["first"])
            finally:
                writer.kill()
                errors = writer.communicate()[1].decode("utf-8", errors="replace")
            self.assertEqual(writer.returncode, 0, errors)
            self.assertGreater(len(seen), 1)
            self.assertEqual(read_json(state)["last"], 300)

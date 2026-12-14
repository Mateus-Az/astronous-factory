"""Check source bytes after interruptions while recording, mutating and restoring."""

import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from astronous.common.errors import StateError
from astronous.common.files import read_yaml
from astronous.quality.mutation import journal, runner
from astronous.quality.mutation.cli import DEFAULTS_FILE
from astronous.quality.mutation.config import build_config
from astronous.quality.mutation.operators import Mutation
from astronous.quality.mutation.process import CommandResult
from tests.support.recovery import crash_each

ORIGINAL = b"enabled = True\r\n"


def mutate(root: Path) -> None:
    settings = {**read_yaml(DEFAULTS_FILE), "worktree": root, "state_dir": root / "state"}
    change = Mutation("item.py", 1, "boolean", "True", "False", "enabled = False")
    with patch.object(runner, "run_command", return_value=CommandResult(1, "")):
        runner._try_mutation(build_config(settings, {}), change, {}, 1)


class MutationRecoveryTest(unittest.TestCase):
    def test_failed_journal_never_reopens_the_source_for_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "item.py").write_bytes(ORIGINAL)
            with (
                patch("os.fsync", side_effect=OSError(errno.ENOSPC, "disk full")),
                patch.object(Path, "write_bytes") as write,
                self.assertRaises(OSError),
            ):
                mutate(root)
            write.assert_not_called()

    def test_every_interruption_restores_the_original_once(self) -> None:
        def restart(root: Path) -> None:
            journal.recover(root / "state", root)
            self.assertEqual((root / "item.py").read_bytes(), ORIGINAL)
            self.assertEqual(journal.recover(root / "state", root), 0)

        crash_each(mutate, restart, lambda root: (root / "item.py").write_bytes(ORIGINAL))

    def test_missing_source_does_not_cost_the_last_copy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal.record(root / "state", root, "item.py", ORIGINAL)
            self.assertEqual(journal.recover(root / "state", root), 1)
            self.assertEqual((root / "item.py").read_bytes(), ORIGINAL)

    def test_restore_does_not_follow_a_replacement_link(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journal.record(root / "state", root, "item.py", ORIGINAL)
            (root / "item.py").symlink_to("other")
            with self.assertRaises(StateError):
                journal.recover(root / "state", root)
            self.assertFalse((root / "other").exists())
            self.assertTrue(journal.journal_path(root / "state", root).exists())

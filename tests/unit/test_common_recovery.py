"""Exercise partial journal writes with a process-local file limit on an isolated fixture."""

import errno
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.files import append_line
from tests.support.recovery import crash_each, together


class AppendRecoveryTest(unittest.TestCase):
    def test_competing_appends_leave_both_records_intact(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder) / "events"
            first, second = "a" * 65536, "b" * 65536
            together(lambda: append_line(journal, first), lambda: append_line(journal, second))
            self.assertEqual(sorted(journal.read_text().splitlines()), [first, second])

    @unittest.skipIf(sys.platform == "win32", "Windows has no file size limit for one process; see below")
    def test_short_write_does_not_damage_the_next_record(self) -> None:
        import resource

        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "events"
            append_line(journal, "first")

            def limited_writer() -> None:
                resource.setrlimit(resource.RLIMIT_FSIZE, (8, 8))
                with self.assertRaises(OSError) as error:
                    append_line(journal, "second")
                self.assertEqual(error.exception.errno, errno.EFBIG)

            together(limited_writer, lambda: None)
            append_line(journal, "second")
            self.assertEqual(journal.read_text(), "first\nsecond\n")

    def test_a_write_that_fails_halfway_leaves_no_fragment(self) -> None:
        opened = Path.open

        def on_a_full_disk(path: Path, *arguments: Any, **options: Any) -> Any:
            stream = opened(path, *arguments, **options)
            write, room = stream.write, iter([3])

            def short(data: bytes) -> int:
                if count := next(room, 0):
                    return write(data[:count])
                raise OSError(errno.ENOSPC, "no space left")

            stream.write = short
            return stream

        with tempfile.TemporaryDirectory() as directory:
            journal = Path(directory) / "events"
            append_line(journal, "first")
            with mock.patch.object(Path, "open", on_a_full_disk), self.assertRaises(OSError):
                append_line(journal, "second")
            append_line(journal, "third")
            self.assertEqual(journal.read_text(), "first\nthird\n")

    def test_killing_the_writer_keeps_whole_lines_and_releases_the_lock(self) -> None:
        def append(root: Path) -> None:
            append_line(root / "events", "second")

        def restart(root: Path) -> None:
            journal = root / "events"
            if journal.read_text() == "first\n":
                append(root)
            append_line(journal, "third")
            self.assertEqual(journal.read_text(), "first\nsecond\nthird\n")

        crash_each(append, restart, lambda root: append_line(root / "events", "first"))

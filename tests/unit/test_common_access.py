"""Whether a file that must stay private is reported as open to other users."""

import sys
import tempfile
import unittest
from pathlib import Path

from astronous.common.access import is_open_to_others


class OpenToOthersTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "secret"
        self.path.write_text("secret", encoding="utf-8")

    def test_missing_file_is_an_error_and_not_a_private_one(self) -> None:
        with self.assertRaises(FileNotFoundError):
            is_open_to_others(self.path.with_name("missing"))

    @unittest.skipIf(sys.platform == "win32", "Windows has no mode bits that say who can read a file")
    def test_any_right_of_the_group_or_of_everyone_is_reported(self) -> None:
        for mode, expected in ((0o600, False), (0o400, False), (0o640, True), (0o604, True), (0o620, True)):
            with self.subTest(oct(mode)):
                self.path.chmod(mode)
                self.assertEqual(is_open_to_others(self.path), expected)

    @unittest.skipUnless(sys.platform == "win32", "on POSIX the mode bits answer")
    def test_a_new_file_on_windows_is_not_refused(self) -> None:
        self.assertFalse(is_open_to_others(self.path))

"""How paths and texts are spelled by other programs and on other systems."""

import sys
import unittest

from astronous.common.files import decode_written
from astronous.common.paths import comparable, may_leave, same_place, spellings

_WINDOWS = sys.platform == "win32"


class PathTest(unittest.TestCase):
    def test_two_spellings_of_a_windows_place_are_equal(self) -> None:
        self.assertEqual(comparable("C:\\Work\\Shop\\"), comparable("c:/work/shop"))

    def test_case_tells_two_posix_places_apart(self) -> None:
        self.assertNotEqual(comparable("/work/Shop"), comparable("/work/shop"))

    def test_a_path_that_leaves_its_folder_on_any_system_is_seen(self) -> None:
        for path in (
            "/x",
            "../x",
            "a/../../x",
            r"..\x",
            r"a\..\..\x",
            r"C:\x",
            "C:x",
            r"\x",
            r"\\host\share",
        ):
            with self.subTest(path):
                self.assertTrue(may_leave(path))

    def test_a_path_below_its_folder_is_fine(self) -> None:
        self.assertEqual([may_leave(path) for path in ("a", "a/b.txt", "a..b/c", "./a")], [False] * 4)

    def test_only_windows_takes_two_cases_for_one_file(self) -> None:
        self.assertEqual(same_place(".Astronous/rules") == ".astronous/rules", _WINDOWS)
        self.assertEqual(same_place("CLAUDE.md. ") == same_place("claude.md"), _WINDOWS)

    def test_every_spelling_of_a_folder_is_known(self) -> None:
        expected = ("C:\\a", "C:/a", "C:\\\\a") if _WINDOWS else ("C:\\a",)
        self.assertEqual(spellings("C:\\a"), expected)


class WrittenTextTest(unittest.TestCase):
    def test_what_powershell_and_notepad_write_is_read(self) -> None:
        text = "price € 5\n"
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            with self.subTest(encoding):
                self.assertEqual(decode_written(text.encode(encoding)), text)

    def test_other_bytes_are_refused(self) -> None:
        with self.assertRaises(UnicodeDecodeError):
            decode_written(b"\xe9t\xe9")


if __name__ == "__main__":
    unittest.main()

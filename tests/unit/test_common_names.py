import sys
import unittest

from astronous.common.names import (
    decoded,
    encoded,
    file_name,
    name_of,
    plain_names,
    problem_of,
    windows_names,
    windows_problem,
)

_HARD = ("Feature", "feature", "nul", "COM1.txt", "ends.", "ends ", 'a:b|"c"', "100%", "%41", "a\\b", "naïve")


class EncodedNameTest(unittest.TestCase):
    def test_every_name_is_read_back(self) -> None:
        self.assertEqual([decoded(encoded(name)) for name in _HARD], list(_HARD))

    def test_names_windows_confuses_get_different_files(self) -> None:
        files = [encoded(name) for name in _HARD]
        self.assertEqual(len({file.casefold() for file in files}), len(_HARD))

    def test_a_written_name_is_one_windows_accepts(self) -> None:
        self.assertEqual([windows_problem(encoded(name), ()) for name in _HARD], [""] * len(_HARD))

    def test_a_plain_small_name_stays_readable(self) -> None:
        self.assertEqual(encoded("r-12_contact.page"), "r-12_contact.page")

    def test_only_windows_changes_a_name(self) -> None:
        self.assertEqual(file_name("Feature"), "%feature" if sys.platform == "win32" else "Feature")
        self.assertEqual(name_of(file_name("Feature")), "Feature")


class PlainNameTest(unittest.TestCase):
    def test_names_that_differ_in_case_are_numbered(self) -> None:
        self.assertEqual(windows_names(["A.png", "a.png", "b.png"]), ["A.png", "a-2.png", "b.png"])

    def test_a_number_already_taken_is_passed_over(self) -> None:
        self.assertEqual(windows_names(["a-2.png", "a.png", "A.png"]), ["a-2.png", "a.png", "A-3.png"])

    def test_devices_and_refused_characters_are_replaced(self) -> None:
        self.assertEqual(windows_names(["nul", "shot 10:30.png", "end."]), ["_nul", "shot 10_30.png", "end"])

    def test_other_systems_keep_the_names(self) -> None:
        names = ["A.png", "a.png", "nul"]
        self.assertEqual(
            plain_names(names), ["A.png", "a-2.png", "_nul"] if sys.platform == "win32" else names
        )


class ProblemTest(unittest.TestCase):
    def test_each_problem_is_named(self) -> None:
        for name, told in (("Aux.log", "device"), ("a.", "dot"), ("a:b", "does not allow"), ("A", "case")):
            with self.subTest(name):
                self.assertIn(told, windows_problem(name, ["a"]))

    def test_a_name_is_no_twin_of_itself(self) -> None:
        self.assertEqual(windows_problem("a", ["a", "b"]), "")

    def test_only_windows_has_a_problem(self) -> None:
        self.assertEqual(bool(problem_of("nul")), sys.platform == "win32")


if __name__ == "__main__":
    unittest.main()

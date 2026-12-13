"""Check diff scope matching costs without invoking a role."""

import unittest
from fnmatch import fnmatchcase
from unittest.mock import patch

from astronous.quality.roles.scope import out_of_scope


class ScopeTest(unittest.TestCase):
    def test_only_patterns_need_glob_matching(self) -> None:
        paths = ["src/a/file", "src/ab/file", "src/a", "docs/x", "guide", "other"]
        diff = "".join(f"--- a/{path}\n+++ b/{path}\n" for path in paths)
        areas = (*(f"unused/{i}/" for i in range(100)), "src/a/", "guide", "docs/?")
        with patch("astronous.quality.roles.scope.fnmatchcase", wraps=fnmatchcase) as match:
            self.assertEqual(out_of_scope(diff, areas), ["src/ab/file", "src/a", "other"])
        self.assertLessEqual(match.call_count, len(paths))
        self.assertEqual(out_of_scope(diff, areas[::-1]), ["src/ab/file", "src/a", "other"])

    def test_a_glob_ending_in_slash_also_matches_its_literal_prefix(self) -> None:
        paths = ["a*/x", "abc/x", "abc/", "x/y", "x/z"]
        diff = "".join(f"--- a/{path}\n+++ b/{path}\n" for path in paths)
        self.assertEqual(out_of_scope(diff, ("a*/", "x/[yz]")), ["abc/x"])

"""Check test selection costs and name boundaries without reading a repository."""

import re
import unittest
from collections.abc import Iterator

from astronous.quality.precheck.selection import classify_requested

DECLARATION = re.compile(r"test ([\w.-]+)")


class SelectionTest(unittest.TestCase):
    def test_simple_names_share_one_mention_scan(self) -> None:
        class Sources(list[str]):
            passes = 0

            def __iter__(self) -> Iterator[str]:
                self.passes += 1
                return super().__iter__()

        names = frozenset(f"case-{i}" for i in range(100))
        sources = Sources(["test real", " ".join(sorted(names))])
        result = classify_requested(names | {"real", "case"}, sources, DECLARATION)
        self.assertEqual(result, (["case"], sorted(names)))
        self.assertLessEqual(sources.passes, 2)

    def test_punctuation_and_overlapping_names_keep_their_boundaries(self) -> None:
        names = frozenset({"unit", "unit.one", "one", "two", "two.x", "x", "run+it", "more"})
        texts = ["unit.one two.x-y run+it _more test one"]
        self.assertEqual(
            classify_requested(names, texts, DECLARATION),
            (["more", "two.x", "x"], ["run+it", "two", "unit", "unit.one"]),
        )

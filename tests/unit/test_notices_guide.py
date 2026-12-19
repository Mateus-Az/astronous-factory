"""The five-minute guide of notices, run literally: every shell block must succeed and print what the text block says."""

import unittest

from tests.support.guide import ROOT, run_guide


class GuideTest(unittest.TestCase):
    def test_the_five_minute_guide_runs_and_prints_what_it_says(self) -> None:
        for expectation, output in run_guide(ROOT / "docs" / "modules" / "notices.md"):
            for line in filter(None, expectation.splitlines()):
                self.assertIn(line.strip(), output)


if __name__ == "__main__":
    unittest.main()

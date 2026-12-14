"""A contest travels from the input of a job into the prompt of its reviewer."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from astronous.quality.roles import load_config
from astronous.worker.model import Job
from astronous.worker.prompt import Material, build_next_prompt, build_prompt

CONTEST = {"finding": "the total is wrong", "proof": "test_total passes"}


def job(role: str, given: dict[str, object]) -> Job:
    place = SimpleNamespace(expected_base="a" * 40, start_commit="b" * 40)
    return cast(Job, SimpleNamespace(role=role, input=given, subject="web-shop/cart", place=place))


class ContestPromptTest(unittest.TestCase):
    def test_a_contest_reaches_the_first_and_the_resumed_prompt_of_a_review(self) -> None:
        with self.subTest("first"):
            self.check(build_prompt)
        with self.subTest("resumed"):
            self.check(build_next_prompt)

    def check(self, build: object) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        text = build(job("code", {"contested": [CONTEST]}), load_config(), Material(folder))  # type: ignore[operator]
        self.assertIn("the total is wrong | proof: test_total passes", text)
        self.assertIn("contested_answers", text)

    def test_a_review_without_a_contest_is_asked_nothing_about_it(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertNotIn("contested", build_prompt(job("code", {}), load_config(), Material(folder)))


if __name__ == "__main__":
    unittest.main()

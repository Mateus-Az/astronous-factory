"""Check migration coverage without running a planner or changing the queue."""

import unittest
from typing import Any
from unittest.mock import patch

from astronous.planning.decomposer.rules import slice_after
from astronous.planning.decomposer.validate import _three_step_errors


class MigrationTest(unittest.TestCase):
    def test_contraction_dependencies_are_not_searched_per_migration(self) -> None:
        class Dependencies(list[str]):
            searches = 0

            def __contains__(self, item: object) -> bool:
                self.searches += 1
                return super().__contains__(item)

        keys = ["start", *(f"step-{i}" for i in range(100)), "end"]
        migrations = [{"phase": "migrate", "after": ["start"]} for _ in keys[1:-1]]
        slices: list[dict[str, Any]] = [
            {"phase": "expand"},
            *migrations,
            {"phase": "contract", "after": keys[2:-2]},
        ]
        required = Dependencies(slice_after(slices[-1]))

        def dependencies(raw: dict[str, Any]) -> list[str]:
            return required if raw is slices[-1] else slice_after(raw)

        with patch("astronous.planning.decomposer.validate.slice_after", dependencies):
            errors = _three_step_errors(slices, keys)
        self.assertEqual(
            errors,
            [
                f"end: the contraction must depend on every migration; {key} is missing"
                for key in ("step-0", "step-99")
            ],
        )
        self.assertLessEqual(required.searches, 1)

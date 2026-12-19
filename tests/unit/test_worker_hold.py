"""What the owner of a machine keeps: asked with a program, and kept whenever there is no clear answer."""

import sys
import unittest

from astronous.config.model import HOLD_ALL as ALL
from astronous.worker.hold import Holds
from astronous.worker.model import MachineSettings

FREE = {"agent": 4.0, "cpu": 8.0, "gpu": 1.0}


def ends_with(code: int) -> tuple[str, ...]:
    return (sys.executable, "-c", f"raise SystemExit({code})")


class HoldsTest(unittest.TestCase):
    def offer(
        self, *asked: dict[str, tuple[str, ...]], timeout_s: float = 10.0
    ) -> tuple[Holds, dict[str, float]]:
        holds = Holds(timeout_s)
        for commands in asked:
            holds.use(commands)
            holds.look()
        return holds, holds.limit(FREE)

    def test_resource_its_owner_uses_is_not_offered_and_the_rest_is(self) -> None:
        holds, free = self.offer({"gpu": ends_with(0)})
        self.assertEqual(free, {"agent": 4.0, "cpu": 8.0, "gpu": 0.0})
        self.assertEqual(holds.answers, {"gpu": "its owner uses it"})

    def test_any_other_exit_code_means_free(self) -> None:
        for code in (1, 2, 77):
            holds, free = self.offer({"gpu": ends_with(code)})
            self.assertEqual((free, holds.answers), (FREE, {"gpu": ""}))

    def test_hold_of_all_offers_nothing(self) -> None:
        self.assertEqual(self.offer({ALL: ends_with(0)})[1], {})
        self.assertEqual(self.offer({ALL: ends_with(1)})[1], FREE)

    def test_program_that_is_late_or_missing_holds_with_the_reason(self) -> None:
        sleeper = (sys.executable, "-c", "import time; time.sleep(60)")
        holds, free = self.offer({"gpu": sleeper, "cpu": ("/nonexistent/ask-owner",)}, timeout_s=0.2)
        self.assertEqual((free["gpu"], free["cpu"], free["agent"]), (0.0, 0.0, 4.0))
        self.assertIn("did not answer within 0.2 s", holds.answers["gpu"])
        self.assertTrue(holds.answers["cpu"].startswith("/nonexistent/ask-owner cannot start: "))

    def test_nothing_is_offered_before_the_first_answer_or_after_another_question(self) -> None:
        holds = Holds()
        holds.use({"gpu": ends_with(1)})
        self.assertEqual(holds.limit(FREE)["gpu"], 0.0)
        holds.look()
        holds.use({"gpu": ends_with(1)})
        self.assertEqual(holds.limit(FREE)["gpu"], 1.0)
        holds.use({"gpu": ends_with(2)})
        self.assertEqual(holds.limit(FREE)["gpu"], 0.0)

    def test_only_a_new_answer_is_news(self) -> None:
        holds = Holds()
        holds.use({"gpu": ends_with(1)})
        self.assertEqual([holds.look(), holds.look()], [True, False])

    def test_commands_arrive_with_the_settings_of_the_machine(self) -> None:
        settings = MachineSettings.from_dict({"machine": {"hold": {"gpu": ["ask-owner", "--gpu"]}}})
        self.assertEqual(settings.hold, {"gpu": ("ask-owner", "--gpu")})


if __name__ == "__main__":
    unittest.main()

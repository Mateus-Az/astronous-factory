"""The page a new person follows has to be true, command by command."""

import unittest

from tests.e2e.walkthrough import PAGE, comparable, read_steps, run


class WalkthroughTest(unittest.TestCase):
    maxDiff = None

    def test_every_command_prints_what_the_page_shows(self) -> None:
        steps = read_steps(PAGE.read_text(encoding="utf-8"))
        self.assertGreater(len(steps), 15)
        for shown, real in zip(steps, run(steps), strict=True):
            with self.subTest(shown.command.partition("\n")[0]):
                self.assertEqual(comparable(real), comparable(shown))


if __name__ == "__main__":
    unittest.main()

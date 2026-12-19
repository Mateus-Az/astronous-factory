"""From a request to the main branch of three different projects, through the same commands a person types."""

import time
import unittest

from tests.e2e.projects import GAME, LIBRARY, WEB_SITE, Json
from tests.e2e.world import World

CONTACT: Json = {"write": {"pages/contact.html": "<h1>Contact</h1>\n<p>Write to us.</p>\n"}}
WEEKDAY_TEST = """\
import unittest

from weekday import is_weekend


class WeekendTest(unittest.TestCase):
    def test_saturday_and_sunday_are_the_weekend(self) -> None:
        self.assertEqual([is_weekend(day) for day in range(7)], [False] * 5 + [True] * 2)
"""
WRONG_WEEKDAY: Json = {
    "write": {
        "weekday.py": "def is_weekend(day: int) -> bool:\n    return day > 5\n",
        "test_weekday.py": WEEKDAY_TEST,
    }
}
RIGHT_WEEKDAY: Json = {"write": {"weekday.py": {"day > 5": "day > 4"}}}
RIGHT_AT_ONCE: Json = {
    "write": {
        "weekday.py": "def is_weekend(day: int) -> bool:\n    return day > 4\n",
        "test_weekday.py": WEEKDAY_TEST,
    }
}
CHANGES: Json = {
    "verdict": "CHANGES",
    "findings": [
        {
            "severity": "high",
            "reach": "default",
            "axis": "criterion",
            "file": "weekday.py",
            "line": 1,
            "problem": "nobody knows which day is 0",
            "fix": "say it",
            "anchor_kind": "criterion",
            "anchor": "the request",
        }
    ],
}
SPLIT: Json = {
    "verdict": "SPLIT",
    "slices": [
        {
            "key": key,
            "title": title,
            "text": f"{title} in weekday.py.",
            "areas": ["weekday.py"],
            "risk": "low",
            "surfaces": ["api"],
            "estimate_minutes": 10,
            "expected_files": 2,
            "criteria": ["test_weekday passes"],
            "after": after,
        }
        for key, title, after in (("code", "Add is_weekend", []), ("say", "Say which day is 0", ["code"]))
    ],
}
NOTE = "Use one word as the title"


def titled(title: str) -> Json:
    return {"write": {"board.py": {'TITLE = "Slide"': f'TITLE = "{title}"'}}}


class JourneyTest(unittest.TestCase):
    def test_first_configuration_is_valid(self) -> None:
        with World(WEB_SITE) as world:
            self.assertIn("is valid", world.astronous("validate"))

    def test_request_reaches_main_after_a_person_approves(self) -> None:
        with World(WEB_SITE) as world:
            world.start()
            before = world.main()
            world.submit("r-contact", "Add a contact page", {"builder": [CONTACT]})
            question = world.question("approve_batch")
            self.assertEqual(world.main(), before)
            self.assertEqual(
                {(item["name"], item["variant"]) for item in question["evidence"]},
                {
                    (f"captures/{variant}/{page}.txt", variant)
                    for variant in ("desktop", "phone")
                    for page in ("about", "contact", "home")
                },
            )
            as_stranger = (
                "answer",
                question["id"],
                "approve",
                f"--basis={question['basis']}",
                "--by",
                "stranger",
            )
            self.assertIn("may not answer", world.refusal(*as_stranger))
            world.answer(question, "approve")
            world.reaches("r-contact", "main")
            self.assertEqual(world.main(), question["basis"])
            self.assertIn("Write to us", world.file_on_main("pages/contact.html"))
            self.assertEqual(world.path("r-contact"), ["gate", "review", "batch", "main"])

    def test_first_request_loses_no_attempt(self) -> None:
        with World(WEB_SITE) as world:
            world.start_coordinator()
            world.submit("r-contact", "Add a contact page", {"builder": [CONTACT]})
            world.start_worker("machine-a")
            world.question("approve_batch")
            self.assertEqual(
                [job["cause"] for job in world.jobs("r-contact") if job["status"] == "failed"], []
            )

    def test_red_test_sends_the_work_back(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            world.submit("r-weekend", "Add is_weekend", {"builder": [WRONG_WEEKDAY, RIGHT_WEEKDAY]})
            world.land("r-weekend")
            self.assertIn("day > 4", world.file_on_main("weekday.py"))
            path = ["gate", "rework", "queue", "gate", "review", "batch", "main"]
            self.assertEqual(world.path("r-weekend"), path)
            self.assertEqual(len(world.starts("r-weekend", "code")), 1)

    def test_agent_reads_which_test_was_red(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            world.submit("r-weekend", "Add is_weekend", {"builder": [WRONG_WEEKDAY, RIGHT_WEEKDAY]})
            second = world.until(lambda: world.starts("r-weekend")[1:], "a second start of the builder")[0]
            self.assertIn("test_saturday_and_sunday_are_the_weekend", second["prompt"])

    def test_reviewer_sends_the_work_back(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            builds = [RIGHT_AT_ONCE, {"write": {"weekday.py": {"def ": "# Monday is 0.\ndef "}}}]
            plays = {"builder": builds, "code": [CHANGES, {"verdict": "APPROVE"}]}
            world.submit("r-weekend", "Add is_weekend", plays)
            world.land("r-weekend")
            self.assertIn("# Monday is 0.", world.file_on_main("weekday.py"))
            path = ["gate", "review", "rework", "queue", "gate", "review", "batch", "main"]
            self.assertEqual(world.path("r-weekend"), path)

    def test_a_confirmed_lesson_reaches_the_next_agent_that_changes_the_same_file(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            world.submit("r-weekend", "Add is_weekend", {"builder": [WRONG_WEEKDAY, RIGHT_WEEKDAY]})
            (lesson,) = world.until(
                lambda: world.ask("lessons", "list", "--state", "proposal"), "a lesson about the red test"
            )
            world.land("r-weekend")
            world.astronous("lessons", "mark", lesson["id"], "active")
            play = {"write": {"weekday.py": {"def ": "# Monday is 0.\ndef "}}}
            # The coordinator looks at the file every few seconds.
            time.sleep(6)
            world.submit("r-day", "Say which day is 0", {"builder": [play]}, "--area", "weekday.py")
            start = world.until(lambda: world.starts("r-day"), "its builder")[0]
            self.assertIn(lesson["rule"], start["prompt"])

    def test_an_accepted_plan_becomes_requests_that_land_in_order(self) -> None:
        with World(LIBRARY) as world:
            world.configuration["rules"] = {"decomposer": {"broad_from_areas": 2}}
            world.write_configuration()
            world.start()
            # The first request without a name of its own gets this one.
            world.script.write("r-1", {"builder": [RIGHT_AT_ONCE]})
            say = {"write": {"weekday.py": {"def ": "# Monday is 0.\ndef "}}}
            areas = ("--area", "weekday.py", "--area", "test_weekday.py")
            world.submit("r-week", "Add is_weekend", {"planner": [SPLIT], "builder": [say]}, *areas)
            question = world.question("answer_request")
            self.assertIn("2. Say which day is 0 [weekday.py], after code", question["text"])
            world.answer(question, "accept")
            world.land("r-1", "r-week")
            self.assertIn("# Monday is 0.\ndef is_weekend", world.file_on_main("weekday.py"))
            self.assertIn(
                "The other parts of this request are on the base", world.starts("r-week")[0]["prompt"]
            )

    def test_person_refuses_and_approves_the_next_version(self) -> None:
        with World(GAME) as world:
            before = self._refuse(world)
            self.assertEqual(world.main(), before)
            world.land("r-title")
            self.assertIn('"Glide"', world.file_on_main("board.py"))
            self.assertNotIn("Slide 2", world.git("log", "--format=%s", "main"))

    def test_agent_reads_the_note_of_the_person_who_refused(self) -> None:
        with World(GAME) as world:
            self._refuse(world)
            self.assertIn(NOTE, world.starts("r-title")[1]["prompt"])

    def test_why_tells_that_a_person_refused(self) -> None:
        with World(GAME) as world:
            self._refuse(world)
            self.assertIn("reject", world.astronous("why", "r-title"))

    def _refuse(self, world: World) -> str:
        """Refuse the first version, wait for the agent to start again and return what main was before."""
        world.start()
        before = world.main()
        plays = {"builder": [titled("Slide 2"), {"write": {"board.py": {"Slide 2": "Glide"}}}]}
        world.submit("r-title", "Give the game a better title", plays)
        world.answer(world.question("approve_batch"), "reject", "--note", NOTE)
        world.until(lambda: world.starts("r-title")[1:], "a second start of the builder")
        return before

    def test_two_conflicting_branches_in_one_batch_both_reach_main(self) -> None:
        with World(GAME) as world:
            # One batch at a time: while a person looks at the first, the two others gather for the next.
            world.configuration["rules"] = {"merge_train": {"max_lanes": 1}}
            world.write_configuration()
            world.start()
            world.submit("r-notes", "Add notes", {"builder": [{"write": {"NOTES": "Press a key.\n"}}]})
            question = world.question("approve_batch")
            both = {
                "write": {"board.py": {"TITLE = ": 'SUBTITLE = "Glide and merge"\nTITLE = '}},
                "take_base": True,
            }
            for name, title in (("r-glide", "Glide"), ("r-merge", "Merge")):
                world.submit(
                    name, f"Call it {title}", {"builder": [titled(title), both, {"take_base": True}]}
                )
            world.reaches("r-glide", "batch")
            world.reaches("r-merge", "batch")
            world.answer(question, "approve")
            world.land("r-notes", "r-glide", "r-merge")
            self.assertIn('SUBTITLE = "Glide and merge"', world.file_on_main("board.py"))
            builds = {name: len(world.starts(name)) for name in ("r-glide", "r-merge")}
            self.assertEqual(min(builds.values()), 1, builds)
            self.assertGreater(max(builds.values()), 1, builds)

    def test_question_about_an_old_commit_is_no_longer_asked(self) -> None:
        with World(LIBRARY) as world:
            world.start()
            for number in (1, 2):
                write = {"write": {f"week_{number}.py": f"DAYS = {7 * number}\n"}}
                world.submit(f"r-{number}", f"Add week {number}", {"builder": [write]})
                world.until(lambda: len(world.open_questions("approve_batch")) == number, "the next question")  # noqa: B023
            first, second = world.open_questions("approve_batch")
            world.answer(first, "approve")
            world.reaches("r-1", "main")
            world.until(
                lambda: [
                    item for item in world.open_questions("approve_batch") if item["basis"] != second["basis"]
                ],
                "the second batch to be asked about again, on the new main",
            )
            asked = [item["basis"] for item in world.open_questions("approve_batch")]
            self.assertNotIn(second["basis"], asked)
            self.assertEqual(len(asked), 1)
            late = ("answer", second["id"], "approve", f"--basis={second['basis']}", "--by", "owner")
            self.assertIn("has changed", world.refusal(*late))


if __name__ == "__main__":
    unittest.main()

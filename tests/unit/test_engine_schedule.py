"""The cost of a cycle follows what changed: counted, not timed."""

import unittest

from astronous.engine.actions import Action, ActionKind
from astronous.engine.schedule import Schedule
from astronous.engine.subjects import Subject

PLACE = "limit/machine:machine-a"


def wait_for(number: int, *keys: str, check_at: float = 0.0) -> tuple[Subject, Action]:
    subject = Subject("request", f"r-{number:05}", "queue", since=number)
    return subject, Action("", ActionKind.WAIT, subject.key, "", check_at=check_at, wake_on=keys)


class ScheduleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.schedule = Schedule(candidates=10)

    def test_nothing_due_returns_nothing(self) -> None:
        for number in range(10_000):
            self.schedule.wait(*wait_for(number, f"request/r-{number:05}/gate.result", check_at=100))
        self.assertEqual(self.schedule.due(99, 500), ())
        self.assertEqual(len(self.schedule.due(100, 500)), 500)
        self.assertEqual(len(self.schedule.due(100, 500)), 500)

    def test_changed_fact_wakes_only_who_reads_it(self) -> None:
        for number in range(100):
            self.schedule.wait(*wait_for(number, f"request/r-{number:05}/gate.result"))
        self.schedule.changed(["request/r-00042/gate.result"])
        self.assertEqual(self.schedule.due(0, 500), ("request/r-00042",))

    def test_free_place_wakes_the_first_in_order(self) -> None:
        for number in reversed(range(10_000)):
            self.schedule.wait(*wait_for(number, PLACE))
        self.schedule.freed({"machine:machine-a": 1})
        self.assertEqual(self.schedule.due(0, 500), tuple(f"request/r-{n:05}" for n in range(10)))

    def test_place_nobody_took_is_offered_to_the_next_ones(self) -> None:
        for number in range(25):
            self.schedule.wait(*wait_for(number, PLACE))
        self.schedule.freed({"machine:machine-a": 1})
        counts = []
        for _ in range(5):
            due = self.schedule.due(0, 500)
            counts.append(len(due))
            for key in due:
                self.schedule.wait(*wait_for(int(key[-5:]), PLACE))
        self.assertEqual(counts, [10, 10, 5, 0, 0])

    def test_taken_place_is_not_offered_again(self) -> None:
        for number in range(25):
            self.schedule.wait(*wait_for(number, PLACE))
        self.schedule.freed({"machine:machine-a": 1})
        self.assertEqual(len(self.schedule.due(0, 500)), 10)
        self.schedule.taken({"machine:machine-a": 1})
        self.assertEqual(self.schedule.due(0, 500), ())

    def test_open_request_that_ended_and_a_raised_limit_wake_the_first_new_one(self) -> None:
        limit = "limit/open_requests:web-shop"
        for wake in (
            lambda: self.schedule.freed({"open_requests:web-shop": 1}),
            lambda: self.schedule.changed([limit]),
        ):
            for number in range(25):
                self.schedule.wait(*wait_for(number, "offers/builder/web-shop/ui", limit))
            wake()
            self.assertEqual(self.schedule.due(0, 500)[0], "request/r-00000")

    def test_clock_set_back_wakes_who_waits_for_a_time(self) -> None:
        self.schedule.due(1000, 500)
        self.schedule.wait(*wait_for(1, check_at=1030))
        self.assertEqual(self.schedule.due(10, 500), ("request/r-00001",))

    def test_newer_wait_replaces_the_older_time(self) -> None:
        self.schedule.wait(*wait_for(1, check_at=10))
        self.schedule.wait(*wait_for(1, check_at=20))
        self.assertEqual(self.schedule.due(15, 500), ())
        self.assertEqual(self.schedule.due(20, 500), ("request/r-00001",))


if __name__ == "__main__":
    unittest.main()

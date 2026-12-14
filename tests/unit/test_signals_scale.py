"""Check signal limits over a batch without polling or opening real requests."""

import unittest
from dataclasses import replace

from astronous.observability.signals import Fact, Ledger, Limits, decide

LIMITS = Limits(10, 60, 1, 200, 60)


def problem(key: str) -> Fact:
    return Fact("shop", "check", key, "Check failed", "", "low", 10, 1, False)


class SignalLimitTest(unittest.TestCase):
    def test_full_ledger_checks_each_existing_status_once(self) -> None:
        class Status(str):
            comparisons = 0

            def __eq__(self, other: object) -> bool:
                self.comparisons += 1
                return super().__eq__(other)

        initial = decide(Ledger(), [problem("first")], 10, LIMITS).ledger
        cause, case = next(iter(initial.cases.items()))
        status = Status(case.status)
        ledger = Ledger({cause: replace(case, status=status)})
        result = decide(ledger, [problem(str(i)) for i in range(50)], 20, LIMITS)
        self.assertEqual(len(result.held), 50)
        self.assertLessEqual(status.comparisons, 1)

    def test_closing_releases_capacity_but_keeps_the_window_count(self) -> None:
        first = problem("a")
        ledger = decide(Ledger(), [first], 10, LIMITS).ledger
        facts = [problem("c"), replace(first, resolved=True), problem("b")]
        result = decide(ledger, facts, 20, LIMITS)
        self.assertEqual(result, decide(ledger, reversed(facts), 20, LIMITS))
        self.assertEqual([op.action for op in result.operations], ["close", "open"])
        self.assertEqual(result.held, ("shop/check/c",))
        capped = decide(ledger, facts, 20, replace(LIMITS, max_opens_per_window=1))
        self.assertEqual(capped.held, ("shop/check/b", "shop/check/c"))

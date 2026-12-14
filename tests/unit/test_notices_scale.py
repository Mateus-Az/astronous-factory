"""Check grouping costs and quiet hours without sending notices."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from astronous.observability.notices.decide import plan
from astronous.observability.notices.model import Ledger, Matter, Person, QuietHours, Rules

OWNER = Person("owner", ("inbox",), None, "", 60)
RULES = Rules(10, 2, 1000, 1, 5, 1, 60, 3600, "owner")


class NoticeGroupingTest(unittest.TestCase):
    def test_group_never_compares_every_matter_to_its_peers(self) -> None:
        matters = [Matter(str(i), "owner", "shop", "Review", False, i) for i in range(20)]
        with patch.object(Matter, "__eq__", side_effect=AssertionError("peer comparison")):
            result = plan(reversed(matters), Ledger(), {"owner": OWNER}, RULES, 100)
        self.assertEqual(result.held, ())
        (delivery,) = result.deliveries
        self.assertEqual([item.reason for item in delivery.items], ["0", "1"])
        self.assertEqual(delivery.more, 18)

    def test_quiet_hours_hold_only_nonurgent_matters_unless_out_of_deliveries(self) -> None:
        people = {"owner": replace(OWNER, quiet=QuietHours(0, 60, 0))}
        matters = [Matter(key, "owner", "shop", "Review", key == "b", 1) for key in "cab"]
        result = plan(matters, Ledger(), people, RULES, 100)
        self.assertEqual(result, plan(reversed(matters), Ledger(), people, RULES, 100))
        self.assertEqual(result.held, ("a", "c"))
        self.assertEqual(result.deliveries[0].items[0].reason, "b")
        blocked = plan(matters, Ledger(), people, replace(RULES, max_deliveries=0), 100)
        self.assertEqual(blocked.held, ("a", "b", "c"))

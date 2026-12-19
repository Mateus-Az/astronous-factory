"""One broad request from its cut to the approval of a person, with real files, Git and processes.

The agent is scripted; everything that decides is the published code.
"""

import unittest

from astronous.common.errors import StateError
from astronous.engine.state.executions import Failure
from astronous.engine.state.queue import Situation
from astronous.engine.state.transitions import Order
from astronous.quality.collision import build_settings as build_collision
from astronous.quality.collision import parse_branches, plan_notices, scan
from astronous.quality.merge_train.train import ExitCode
from astronous.routing.usage import Reading
from tests.integration.driver import KILLED, PROVIDER, Driver, Session
from tests.integration.world import CART, CART_TEST, NOW

HOUR = 3600.0
REQUEST = """
request: Customers see what they will pay
slices:
  - key: coupon
    title: Cart coupon
    text: Add coupon(total) to shop/coupon.py.
    areas: [shop/coupon.py]
    after: [total]
    criteria: [a test proves that a coupon lowers the total]
    estimate_minutes: 20
    risk: low
    surfaces: [api]
  - key: total
    title: Cart total
    text: Add total(prices) to shop/cart.py and show it in label(prices).
    areas: [shop/cart.py, tests/test_cart.py]
    criteria: [a test proves that total adds the shipping of 5]
    estimate_minutes: 20
    risk: low
    surfaces: [api]
"""
OTHER_REQUEST = """
request: A shop chooses its currency
title: Cart currency
text: Let a shop name its currency in shop/currency.py.
areas: [shop/currency.py]
criteria: [a test proves that the name is configurable]
estimate_minutes: 15
risk: medium
surfaces: [api]
"""
TOTAL = CART.replace("{subtotal(prices)}", "{total(prices)}")
GOOD = {
    "shop/cart.py": f"{TOTAL}\n\ndef total(prices):\n    return subtotal(prices) + 5\n",
    "tests/test_cart.py": f"{CART_TEST}\n    def test_total_adds_the_shipping(self):\n"
    "        self.assertEqual(cart.total([1]), 6)\n",
}
WRONG = {**GOOD, "shop/cart.py": GOOD["shop/cart.py"].replace("+ 5", "- 5")}
CURRENCY = {
    "shop/currency.py": 'NAME = "credits"\n',
    "shop/cart.py": CART.replace("credits", "{currency.NAME}").replace(
        "def subtotal", "from shop import currency\n\n\ndef subtotal", 1
    ),
}


def reading(account: str, used: float, at: float = NOW) -> Reading:
    return Reading(at, PROVIDER, account, "long", used, NOW + 24 * HOUR, "test")


class JourneyTest(Driver):
    def test_broad_request_lands_in_a_batch_and_stops_at_the_approval(self) -> None:
        self.assertEqual(self.submit(REQUEST).order, ("cart-total", "cart-coupon"))
        self.submit(OTHER_REQUEST)
        self.assertEqual(self.situations()["cart-coupon"], Situation.BLOCKED)
        with self.assertRaisesRegex(StateError, "blocked"):
            self.tracker.move("cart-coupon", Order("build"))

        for name, files in (("cart-total", GOOD), ("cart-currency", CURRENCY)):
            self.tracker.move(name, Order("build"))
            self.deliver(name, Session(files))
        self.assertEqual(self.warned(), {"cart-total", "cart-currency"})
        self.assertIn("shop/cart.py", " ".join(self.prompt("cart-currency", "code").warnings))
        for name in ("cart-total", "cart-currency"):
            self.check_gate(name)
            self.assertEqual(self.review(name).stage, "batch")

        before = self.main_commit()
        train = self.open_train(self.candidates(), self.runner())
        batch = train.assemble().batch
        assert batch is not None
        self.assertEqual([item.id for item in batch.branches], ["cart-total"])
        (ejection,) = batch.ejections
        self.assertEqual((ejection.id, ejection.files), ("cart-currency", ("shop/cart.py",)))
        self.tracker.move(ejection.id, Order("rework", f"{ejection.kind}: {ejection.reason}"))

        self.tracker.move("cart-total", Order("tests"))
        for stage in ("evidence", "approval"):
            proof = self.evidence(batch.verdict(), f"{stage}.json")
            self.tracker.move("cart-total", Order(stage, evidence=(proof,)))
        self.assertEqual(
            self.situations(),
            {
                "cart-total": Situation.WAITING_FOR_PERSON,
                "cart-coupon": Situation.BLOCKED,
                "cart-currency": Situation.READY,
            },
        )
        self.assertEqual(train.assemble().code, ExitCode.WAITING_FOR_APPROVAL)
        self.assertEqual(train.approve(batch.number).code, ExitCode.REFUSED)
        self.assertEqual(self.main_commit(), before)

    def test_crashed_agent_is_resumed_in_its_worktree_without_a_return(self) -> None:
        self.submit(REQUEST)
        self.tracker.move("cart-total", Order("build"))
        code, answer = self.build("cart-total", Session(GOOD, end="crash"))
        self.assertEqual((code, answer.valid), (KILLED, False))

        (lost,) = self.recover()
        self.assertEqual((lost.id, lost.worktree), ("cart-total", str(self.worktree_of("cart-total"))))
        _, pack = self.pack("cart-total", "resume")
        self.assertIn("tests/test_cart.py", pack.partition("## State and resume")[2])
        self.deliver("cart-total", Session({}))
        request = self.check_gate("cart-total")
        self.assertEqual((request.stage, request.round, request.reworks), ("review", 1, 0))

    def test_red_test_returns_the_work_and_raises_the_effort(self) -> None:
        self.submit(REQUEST)
        self.tracker.move("cart-total", Order("build"))
        first = self.choose("cart-total", "builder", 1, None)
        self.deliver("cart-total", Session(WRONG))
        old = self.evidence(
            {"commit": self.requests()["cart-total"].branch.commit, "round": 1, "passed": True}
        )
        returned = self.check_gate("cart-total")
        self.assertEqual((returned.stage, returned.reworks), ("rework", 1))
        self.assertIn("test_total_adds_the_shipping", returned.reason)

        request = self.tracker.move("cart-total", Order("build"))
        second = self.choose("cart-total", "builder", request.round, None)
        self.assertEqual((first.effort, second.effort, request.round), ("medium", "high", 2))
        self.deliver("cart-total", Session(GOOD))
        with self.assertRaises(StateError):
            self.tracker.move("cart-total", Order("review", evidence=(old,)))
        self.assertEqual(self.check_gate("cart-total").stage, "review")

    def test_exhausted_account_moves_work_and_then_holds_it_until_renewal(self) -> None:
        self.submit(REQUEST)
        self.readings = [reading("account-a", 100), reading("account-b", 40)]
        self.assertEqual(self.choose("cart-total", "builder", 1, None).account, "account-b")

        self.tracker.move("cart-total", Order("build"))
        self.build("cart-total", Session(GOOD, end="crash"))
        self.clock.advance(HOUR)
        self.readings.append(reading("account-b", 100, self.clock()))
        waiting = self.choose("cart-total", "builder", 1, "account-b")
        self.assertEqual((waiting.action, waiting.account), ("wait", None))
        request = self.tracker.fail("cart-total", Failure("builder", "quota exhausted"))
        self.assertEqual((request.stage, request.reworks), ("build", 0))
        self.assertEqual(self.situations()["cart-total"], Situation.RETRY_LATER)

        self.clock.advance(24 * HOUR)
        self.assertEqual(self.situations()["cart-total"], Situation.READY)
        self.assertEqual(self.choose("cart-total", "builder", 1, "account-b").account, "account-b")
        self.deliver("cart-total", Session({}))
        self.assertEqual(self.check_gate("cart-total").stage, "review")

    def warned(self) -> set[str]:
        """Return who hears about a collision between the branches that are being worked on."""
        branches = parse_branches(
            {name: str(self.worktree_of(name)) for name in self.requests() if self.worktree_of(name).exists()}
        )
        settings = build_collision({})
        notices = plan_notices(scan(branches, settings), (), settings.notice_severity).send
        return {name for notice in notices for name in notice.recipients}

    def situations(self) -> dict[str, Situation]:
        items, problems = self.tracker.queue()
        self.assertEqual(problems, [])
        return {item.id: item.situation for item in items}


if __name__ == "__main__":
    unittest.main()

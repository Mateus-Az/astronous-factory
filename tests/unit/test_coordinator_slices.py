"""A broad request goes to a planner, a person sees its slices, and accepted ones are ordinary requests with an order."""

import json
import unittest
from dataclasses import replace
from typing import Any

from astronous.coordinator.api import Role
from astronous.engine.flow_parser import parse_flow
from tests.unit.test_coordinator_flow import observe_base
from tests.unit.test_coordinator_world import FLOW, WorldTest, complete_stages

AREAS = ["shop/cart", "shop/label", "shop/invoice"]


def cut(key: str, *after: str, **changes: Any) -> dict[str, Any]:
    return {
        "key": key,
        "title": f"Change {key}",
        "text": f"Round the sums of {key} once.",
        "areas": [f"shop/{key}"],
        "risk": "low",
        "surfaces": ["api"],
        "estimate_minutes": 20,
        "expected_files": 2,
        "criteria": [f"test_{key} passes"],
        "after": list(after),
        **changes,
    }


SLICES = [cut("cart"), cut("label", "cart"), cut("invoice", "cart", "label")]


class SlicesTest(WorldTest):
    rules: dict[str, Any] = {"broad_from_areas": 3}
    changes: dict[str, Any] = {}

    def setUp(self) -> None:
        super().setUp()
        rules = {"state": {"stages": complete_stages()}, "decomposer": self.rules}
        self.world = self.make_world(rules=rules, **self.changes)
        self.worker = self.world.join()
        observe_base(self.worker)

    def claim(self, *areas: str, name: str = "sums") -> dict[str, Any]:
        self.world.request(name, areas=list(areas), text="Sums are off by one cent.")
        return self.next_job()

    def next_job(self) -> dict[str, Any]:
        self.world.run()
        (job,) = self.worker.claim()
        return job

    def propose(self, slices: list[dict[str, Any]], verdict: str = "split") -> None:
        output = {"verdict": verdict, "summary": "s", "slices": slices}
        self.worker.finish(self.claim(*AREAS), output=output)
        self.world.run()

    def question(self) -> dict[str, Any]:
        (found,) = self.world.ask("GET", "questions")["items"]
        return dict(found)

    def answer(self, value: str, note: str = "") -> Any:
        question = self.question()
        path = f"questions/{question['id'].replace('/', '%2F')}/answer"
        body = {"answer": value, "by": "owner", "basis": question["basis"], "note": note}
        reply = self.world.call(Role.OPERATOR, "POST", path, body)
        self.world.run()
        return reply

    def requests(self) -> dict[str, dict[str, Any]]:
        rows = self.world.rows("SELECT * FROM subjects WHERE kind = 'request' ORDER BY since, id")
        return {str(row["id"]): {**row, "record": json.loads(row["record"])} for row in rows}


class CutTest(SlicesTest):
    def test_a_broad_request_goes_to_a_planner_that_may_not_write(self) -> None:
        job = self.claim(*AREAS)
        self.assertEqual((job["spec"]["role"], job["spec"]["access"]), ("planner", "read"))
        self.assertIn("estimate_minutes up to 40", job["spec"]["input"]["messages"][0])
        self.assertEqual(self.world.stage("request/sums"), "plan")

    def test_a_narrow_one_goes_to_a_builder(self) -> None:
        self.assertEqual(self.claim("shop/cart", "shop/label")["spec"]["role"], "builder")

    def test_a_person_reads_every_slice_before_anything_is_created(self) -> None:
        self.propose(SLICES)
        question = self.question()
        self.assertIn("2. Change label [shop/label], after cart: - test_label passes", question["text"])
        self.assertEqual(question["options"], ["accept", "refuse"])
        self.assertEqual(list(self.requests()), ["request/sums"])

    def test_accepted_slices_are_requests_in_order_and_the_request_is_the_last(self) -> None:
        self.propose(SLICES)
        self.assertEqual(self.answer("accept").status, 200)
        found = self.requests()
        cart, label = (name for name in found if name != "request/sums")
        needs = {name: row["record"]["request"]["depends_on"] for name, row in found.items()}
        self.assertEqual(needs, {cart: [], label: [cart], "request/sums": [cart, label]})
        self.assertEqual({row["stage"] for name, row in found.items() if name != cart}, {"queue"})
        last = found["request/sums"]["record"]
        self.assertEqual(last["request"]["areas"], ["shop/invoice"])
        self.assertIn("Round the sums of invoice once.", last["plan"]["text"])
        self.assertIn("it works", last["plan"]["done_when"])
        self.assertEqual(last["plan"]["asked"], "Sums are off by one cent.")
        self.assertNotIn("feedback", last)
        (job,) = self.worker.claim()
        self.assertEqual((job["spec"]["subject"], job["spec"]["role"]), (cart, "builder"))
        self.assertEqual(job["spec"]["input"]["findings"], [])

    def test_a_slice_is_never_cut_again(self) -> None:
        wide = cut("cart", areas=["shop/cart/a", "shop/cart/b", "shop/cart/c"])
        self.propose([wide, cut("label", "cart")])
        self.answer("accept")
        (job,) = self.worker.claim()
        self.assertEqual(job["spec"]["role"], "builder")

    def test_a_refused_plan_is_built_whole_and_the_builder_reads_why(self) -> None:
        self.propose(SLICES)
        self.answer("refuse", "these three lines belong together")
        (job,) = self.worker.claim()
        self.assertEqual((job["spec"]["role"], job["spec"]["input"]["areas"]), ("builder", AREAS))
        self.assertIn("belong together", job["spec"]["input"]["findings"][0]["reason"])
        self.assertEqual(list(self.requests()), ["request/sums"])

    def test_a_planner_that_finds_it_small_enough_asks_nobody(self) -> None:
        self.propose([], "whole")
        (job,) = self.worker.claim()
        self.assertEqual((job["spec"]["role"], job["spec"]["input"]["findings"]), ("builder", []))
        self.assertEqual(self.world.ask("GET", "questions")["items"], [])

    def test_a_plan_that_breaks_a_rule_is_a_failed_try_and_the_next_one_reads_every_error(self) -> None:
        self.propose([cut("cart", estimate_minutes=900), cut("label", "nobody")])
        self.world.now += 3600
        self.worker.sync()
        observe_base(self.worker)
        job = self.next_job()
        self.assertEqual(job["spec"]["role"], "planner")
        reason = job["spec"]["input"]["attempts"][0]["reason"]
        self.assertIn("estimate", reason)
        self.assertIn("nobody", reason)

    def test_a_cancelled_slice_brings_the_request_to_a_person(self) -> None:
        self.propose([cut("cart"), cut("label", "cart")])
        self.answer("accept")
        cart = next(name for name in self.requests() if name != "request/sums")
        row = self.requests()[cart]
        self.world.ask(
            "POST", f"requests/{cart.partition('/')[2]}/cancel", {"version": row["version"], "reason": "no"}
        )
        self.world.run()
        self.assertEqual(self.world.stage("request/sums"), "escalated")


class FullQueueTest(SlicesTest):
    def setUp(self) -> None:
        super().setUp()
        factory = replace(self.world.configuration.factory, queued_requests=1)
        self.world.configuration = replace(self.world.configuration, factory=factory)
        self.world.stop()
        self.world.start()
        self.worker = self.world.join()
        observe_base(self.worker)

    def test_without_room_for_all_slices_none_is_created_and_the_question_stays_open(self) -> None:
        self.propose(SLICES)
        self.assertEqual(self.answer("accept").status, 429)
        self.assertEqual(list(self.requests()), ["request/sums"])
        self.assertEqual(self.question()["options"], ["accept", "refuse"])


class OffTest(SlicesTest):
    rules = {}

    def test_without_a_limit_nothing_is_broad(self) -> None:
        self.assertEqual(self.claim(*AREAS)["spec"]["role"], "builder")


class OldFlowTest(SlicesTest):
    old = FLOW.source.replace("accepted, refused, broad]", "accepted, refused]")
    lines = [line for line in old.splitlines() if "plan.result" not in line and "plan.answer" not in line]
    start = next(n for n, line in enumerate(lines) if "id: R34" in line)
    del lines[start : start + 5]
    start = next(n for n, line in enumerate(lines) if line.startswith("    plan:"))
    del lines[start : start + 5]
    changes = {
        "flows": {"standard": parse_flow("\n".join(lines).replace("queue, plan, build", "queue, build"))}
    }

    def test_a_flow_from_before_the_planner_builds_the_request_whole(self) -> None:
        self.assertEqual(self.claim(*AREAS)["spec"]["role"], "builder")


if __name__ == "__main__":
    unittest.main()

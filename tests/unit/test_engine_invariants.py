"""Exercise decision and recovery boundaries using the packaged flow and local test doubles."""

import random
import unittest
from collections import UserDict

from astronous.common.errors import ConfigError
from astronous.engine.actions import ActionKind
from astronous.engine.decide import decide
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.flow import WATCHING
from astronous.engine.flow_checks import check_flow
from astronous.engine.flow_parser import parse_flow
from astronous.engine.records import decode_facts, decode_state, encode
from astronous.engine.subjects import State, Subject
from tests.unit.engine_world import FLOW, NOW
from tests.unit.test_engine_decide import (
    COMMIT,
    OTHER_COMMIT,
    PLACES,
    UNKNOWN,
    decide_one,
    decide_queue,
    ended,
    facts_about,
    queued,
    subject,
)


class RandomWorldTest(unittest.TestCase):
    def test_seeded_worlds_respect_decision_invariants(self) -> None:
        source = random.Random(20261212)
        for number in range(2048):
            approval = source.choice(
                [
                    Fact("approve", basis=COMMIT),
                    Fact("approve", basis=OTHER_COMMIT),
                    Fact("reject", basis=COMMIT),
                    UNKNOWN,
                ]
            )
            base = source.choice([True, False, UNKNOWN])
            gate = source.choice(["passed", "failed", UNKNOWN])
            review = source.choice(["approve", "changes", "unsure", UNKNOWN])
            request = subject(source.choice(["review", "gate"]), reworks=source.randrange(4))
            batch = subject("merge", kind="batch")
            items = [request, batch, queued(2), queued(3)]
            facts = PLACES | facts_about(batch, approval_answer=approval, base_current=base)
            facts |= facts_about(request, gate_result=gate, review_missing=[], review_result=review)
            for item in items[2:]:
                facts |= facts_about(item, plan_status="accepted", dependencies_open=[])
            reserved = {"account:account-a": source.randrange(3)}
            actions = decide(FLOW, State(tuple(items), reserved), facts, NOW)
            source.shuffle(items)
            pairs = list(facts.items())
            source.shuffle(pairs)
            self.assertEqual(actions, decide(FLOW, State(tuple(items), reserved), dict(pairs), NOW), number)
            self.assertEqual({a.subject for a in actions if a.reason}, {item.key for item in items}, number)
            starts = sum(a.kind is ActionKind.START_AGENT for a in actions)
            self.assertLessEqual(starts + reserved["account:account-a"], 2, number)
            for action in actions:
                if action.kind is ActionKind.MERGE:
                    self.assertIs(approval.status, FactStatus.KNOWN, number)
                    self.assertEqual(approval.value, "approve", number)
                    self.assertEqual(action.arguments["commit"], batch.commit, number)
                    self.assertEqual(approval.basis, action.arguments["commit"], number)
                    self.assertIs(base, True, number)
                if action.to == "batch" and action.subject == request.key:
                    self.assertEqual((gate, review), ("passed", "approve"), number)
                if action.to == "rework":
                    self.assertLess(request.reworks, FLOW.limits.reworks, number)


class DecisionTest(unittest.TestCase):
    def test_gate_cannot_bypass_a_completed_negative_review(self) -> None:
        for verdict in ("changes", "unsure", UNKNOWN):
            (action,) = decide_one(
                subject("gate"), gate_result="passed", review_missing=[], review_result=verdict
            )
            self.assertNotEqual(action.to, "batch", verdict)

    def test_review_cannot_override_a_failed_or_unknown_gate(self) -> None:
        for result in ("failed", UNKNOWN):
            (action,) = decide_one(
                subject("review"), gate_result=result, review_missing=[], review_result="approve"
            )
            self.assertNotEqual(action.to, "batch", result)

    def test_always_cannot_restart_escalated_work_without_a_person(self) -> None:
        restart = "    - {id: restart, except: [queue], to: queue}"
        source = FLOW.source.replace("  always:", "  always:\n" + restart, 1)
        with self.assertRaises(ConfigError):
            check_flow(parse_flow(source))

    def test_start_with_move_cannot_exceed_rework_limit(self) -> None:
        source = FLOW.source.replace("to: rework}", "to: rework, do: run, job: gate}", 1)
        flow = parse_flow(source)
        check_flow(flow)
        item = subject("gate", reworks=flow.limits.reworks)
        (action,) = decide(flow, State((item,)), PLACES | facts_about(item, gate_result="failed"), NOW)
        self.assertEqual((action.kind, action.to), (ActionKind.MOVE, "escalated"))

    def test_unknown_item_list_blocks_fallback(self) -> None:
        source = FLOW.source.replace('[review.missing, "!=", []]', "[gate.result, ==, passed]")
        flow = parse_flow(source)
        check_flow(flow)
        item = subject("review")
        facts = facts_about(item, gate_result="passed", review_missing=UNKNOWN, review_result="approve")
        (action,) = decide(flow, State((item,)), facts, NOW)
        self.assertEqual(action.kind, ActionKind.WAIT)
        self.assertIn("review.missing", action.reason)

    def test_reviewer_permutation_does_not_change_action_bytes(self) -> None:
        item = subject("review")
        first = decide_one(item, gate_result="passed", review_missing=["image", "code"])
        second = decide_one(item, gate_result="passed", review_missing=["code", "image"])
        self.assertEqual(first, second)

    def test_one_order_per_reviewer(self) -> None:
        actions = decide_one(subject("review"), gate_result="passed", review_missing=["code", "code"])
        self.assertEqual([action.arguments["item"] for action in actions], ["code"])

    def test_one_wait_does_not_read_every_agent_reservation(self) -> None:
        class Reservations(UserDict[str, int]):
            reads = 0

            def __getitem__(self, name: str) -> int:
                self.reads += 1
                return super().__getitem__(name)

        reserved = Reservations({f"machine:{n}": 1 for n in range(1000)})
        item = subject("gate")
        (wait,) = decide(FLOW, State((item,), reserved), facts_about(item, gate_result=UNKNOWN), NOW)
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertEqual(reserved.reads, 0)

    def test_exhausted_reviewer_releases_unused_reservations(self) -> None:
        failed = tuple(ended(n, NOW - 900, slot="start_agent:reviewer:z") for n in (1, 2))
        first, second = subject("review", work=failed), queued(2)
        facts = PLACES | facts_about(first, gate_result="passed", review_missing=["a", "z"])
        facts |= facts_about(second, plan_status="accepted", dependencies_open=[])
        state = State((first, second), {"account:account-a": 1})
        move, builder = decide(FLOW, state, facts, NOW)
        self.assertEqual((move.to, builder.kind), ("escalated", ActionKind.START_AGENT))

    def test_unnamed_resource_cannot_hide_a_full_account(self) -> None:
        uses = {"": 1, "account:account-a": 1}
        pool = Fact([{"id": "p", "uses": uses}], observed_at=NOW)
        (action,) = decide_queue(
            queued(1), facts={"offers/builder/default": pool}, reserved={"account:account-a": 2}
        )
        self.assertEqual(action.kind, ActionKind.WAIT)

    def test_invalid_offer_id_does_not_break_the_cycle(self) -> None:
        pool = Fact([{"id": [], "uses": {"account:account-a": 1}}], observed_at=NOW)
        (action,) = decide_queue(queued(1), facts={"offers/builder/default": pool})
        self.assertEqual(action.kind, ActionKind.WAIT)

    def test_merge_respects_retry_time_without_an_offer(self) -> None:
        failed = ended(1, NOW, slot="merge:base", not_before=NOW + 120)
        batch = subject("merge", kind="batch", work=(failed,))
        (action,) = decide_one(batch, approval_answer="approve", base_current=True)
        self.assertEqual((action.kind, action.check_at), (ActionKind.WAIT, NOW + 120))

    def test_large_retry_budget_keeps_backoff_capped(self) -> None:
        flow = parse_flow(FLOW.source.replace("attempts: 3", "attempts: 2000"))
        check_flow(flow)
        request = subject("gate", work=tuple(ended(n, NOW) for n in range(1, 1026)))
        (action,) = decide(flow, State((request,)), facts_about(request), NOW)
        self.assertEqual(action.check_at, NOW + flow.limits.retry_max)

    def test_record_of_a_decision_gives_the_same_actions_for_any_key_order(self) -> None:
        item = Subject("repository", "web-shop", WATCHING)
        fact = Fact([{"right": "b", "left": "a"}], observed_at=NOW, basis="episode")
        facts = {
            f"{item.key}/batch_plan.ready": Fact([], observed_at=NOW),
            f"{item.key}/collision.open": fact,
        }
        state = State((item,))
        actions = decide(FLOW, state, facts, NOW)
        self.assertIn("W4", [action.rule for action in actions])
        again = decide(FLOW, decode_state(encode(state)), decode_facts(encode(facts)), NOW)
        self.assertEqual(encode(again), encode(actions))


if __name__ == "__main__":
    unittest.main()

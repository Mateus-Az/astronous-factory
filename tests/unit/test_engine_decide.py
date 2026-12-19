"""Behavior of the decision: data in, actions out."""

import ast
import random
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.engine import decide as decide_module
from astronous.engine.actions import Action, ActionKind
from astronous.engine.decide import decide
from astronous.engine.facts import Fact, FactStatus
from astronous.engine.records import encode
from astronous.engine.subjects import State, Subject, Work, WorkStatus
from tests.unit.engine_world import FLOW, NOW, bound_to, offer

COMMIT = "a" * 40
OTHER_COMMIT = "b" * 40
PLACES: dict[str, Fact] = {
    **{
        f"offers/{job}/default": Fact([offer("machine-a"), offer("machine-b")], observed_at=NOW)
        for job in ("builder", "reviewer", "gate", "tests", "evidence", "after")
    },
    **{
        f"limit/{name}": Fact(2, observed_at=NOW)
        for name in ("machine:machine-a", "machine:machine-b", "account:account-a")
    },
}
UNKNOWN = Fact(status=FactStatus.UNKNOWN, observed_at=NOW, reason="the source is down")
GATE_KEY = f"request/r-1/run:gate/e3/{COMMIT}/a"


def subject(stage: str, **changes: Any) -> Subject:
    values = {
        "kind": "request",
        "id": "r-1",
        "entry": 3,
        "since": NOW,
        "commit": COMMIT,
        "repository": "web-shop",
    }
    return Subject(**{**values, "stage": stage, **changes})


def facts_about(item: Subject, **values: Any) -> dict[str, Fact]:
    """Build current facts; `gate_result="passed"` is the fact `gate.result`. Those not given are absent."""
    absent = Fact(status=FactStatus.ABSENT, observed_at=NOW)
    facts = {f"{item.key}/{name}": absent for name in FLOW.facts}
    for name, value in values.items():
        fact = name.replace("_", ".", 1)
        known = value if isinstance(value, Fact) else Fact(value, observed_at=NOW, basis=bound_to(item, fact))
        facts[f"{item.key}/{fact}"] = known
    return facts


def decide_one(item: Subject, now: float = NOW, **values: Any) -> list[Action]:
    return decide(FLOW, State((item,)), PLACES | facts_about(item, **values), now)


def queued(number: int, **changes: Any) -> Subject:
    values = {
        "id": f"r-{number}",
        "entry": 1,
        "commit": "",
        "areas": (f"src/{number}",),
        "since": NOW + number,
    }
    return subject("queue", **{**values, **changes})


def decide_queue(*items: Subject, facts: dict[str, Fact] | None = None, **state: Any) -> list[Action]:
    found = PLACES | (facts or {})
    for item in items:
        found |= facts_about(item, plan_status="accepted", dependencies_open=[])
    return decide(FLOW, State(items, **state), found, NOW)


def returned(number: int, **changes: Any) -> Subject:
    """Build a request that is back in the queue after its builder ran, or could not be started."""
    values: dict[str, Any] = {"reason": "stopped", "has_started": True, **changes}
    key = f"request/r-{number}/start_agent:builder/e1/-/a1"
    work = Work(key, "start_agent:builder", 1, "-", 1, WorkStatus.FAILED, **values)
    return queued(number, entry=3, work=(work,))


def ended(number: int, ended_at: float, **changes: Any) -> Work:
    key = f"{GATE_KEY}{number}"
    work = Work(
        key, "run:gate", 3, COMMIT, number, WorkStatus.FAILED, ended_at=ended_at, reason="machine lost"
    )
    return replace(work, **changes)


class DeterminismTest(unittest.TestCase):
    def test_shuffled_input_gives_the_same_actions(self) -> None:
        stages = ("queue", "build", "gate", "review", "batch", "rework", "escalated", "main")
        items = [
            subject(
                stages[n % len(stages)],
                id=f"r-{n}",
                since=NOW - n % 7,
                priority=n % 3,
                areas=(f"src/{n % 4}",),
            )
            for n in range(80)
        ]
        facts = dict(PLACES)
        for item in items:
            facts |= facts_about(
                item, plan_status="accepted", dependencies_open=[], review_missing=["code", "image"]
            )
        expected = encode(decide(FLOW, State(tuple(items)), facts, NOW))
        source = random.Random(7)
        for _ in range(200):
            source.shuffle(items)
            pairs = list(facts.items())
            source.shuffle(pairs)
            self.assertEqual(encode(decide(FLOW, State(tuple(items)), dict(pairs), NOW)), expected)

    def test_the_decision_imports_nothing_that_reads_the_world(self) -> None:
        forbidden = {"time", "random", "os", "subprocess", "socket", "pathlib", "datetime", "secrets", "uuid"}
        folder = Path(str(decide_module.__file__)).parent
        for name in ("decide", "steps", "orders", "places", "situation", "facts", "actions", "subjects"):
            tree = ast.parse((folder / f"{name}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.assertFalse({alias.name for alias in node.names} & forbidden, name)
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn(node.module, forbidden, name)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotEqual(node.func.id, "open", name)

    def test_every_subject_gets_an_answer_in_every_stage(self) -> None:
        for kind in ("request", "batch"):
            for stage in FLOW.subjects[kind].stages:
                item = subject(stage, kind=kind)
                actions = decide(FLOW, State((item,)), {}, NOW)
                self.assertTrue(actions, f"{kind}.{stage}")
                self.assertTrue(all(action.reason for action in actions), f"{kind}.{stage}")


class ThreeAnswersTest(unittest.TestCase):
    def test_unknown_result_waits_and_names_the_fact(self) -> None:
        (wait,) = decide_one(subject("gate"), gate_result=UNKNOWN)
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertIn("gate.result is unknown: the source is down", wait.reason)
        self.assertIn("request/r-1/gate.result", wait.wake_on)
        self.assertGreater(wait.check_at, NOW)

    def test_unknown_result_escalates_only_at_the_deadline(self) -> None:
        item = subject("gate")
        (before,) = decide_one(item, NOW + 150 * 60 - 1, gate_result=UNKNOWN)
        (after,) = decide_one(item, NOW + 150 * 60, gate_result=UNKNOWN)
        self.assertEqual((before.kind, after.kind, after.to), (ActionKind.WAIT, ActionKind.MOVE, "escalated"))

    def test_unknown_merge_does_not_hold_a_passed_gate(self) -> None:
        (action,) = decide_one(subject("gate"), git_merged=UNKNOWN, gate_result="passed", review_missing=[])
        self.assertEqual((action.kind, action.to), (ActionKind.MOVE, "batch"))

    def test_old_observation_counts_as_unknown(self) -> None:
        item = queued(1)
        old = {key: replace(fact, observed_at=NOW - 301) for key, fact in PLACES.items()}
        (wait,) = decide_queue(item, facts=old)
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertIn("too old", wait.reason)

    def test_observation_made_before_the_clock_was_set_back_is_unknown(self) -> None:
        ahead = {key: replace(fact, observed_at=NOW + 86400) for key, fact in PLACES.items()}
        (wait,) = decide_queue(queued(1), facts=ahead)
        self.assertIn("too old", wait.reason)

    def test_absent_fact_is_not_different_from_anything(self) -> None:
        # R5 reads `dependencies.cancelled != []`; absent must not escalate.
        (action,) = decide_queue(queued(1))
        self.assertEqual(action.kind, ActionKind.START_AGENT)

    def test_value_outside_the_declared_ones_is_unknown(self) -> None:
        (wait,) = decide_one(subject("gate"), gate_result="probably")
        self.assertIn("not valid", wait.reason)


class BindingTest(unittest.TestCase):
    def test_new_commit_sends_a_reviewed_request_back_to_the_gate(self) -> None:
        item = subject("review", commit=OTHER_COMMIT)
        approved = Fact("approve", observed_at=NOW, basis=COMMIT)
        passed = Fact("passed", observed_at=NOW, basis=COMMIT)
        nothing_missing = Fact([], observed_at=NOW, basis=COMMIT)
        (action,) = decide_one(
            item, gate_result=passed, review_result=approved, review_missing=nothing_missing
        )
        self.assertEqual((action.rule, action.to), ("R3", "gate"))

    def test_approval_of_another_commit_never_merges(self) -> None:
        item = subject("merge", kind="batch", commit=OTHER_COMMIT)
        (action,) = decide_one(
            item, approval_answer=Fact("approve", observed_at=NOW, basis=COMMIT), base_current=True
        )
        self.assertEqual(action.kind, ActionKind.WAIT)

    def test_moved_base_assembles_again(self) -> None:
        item = subject("approval", kind="batch")
        (action,) = decide_one(item, approval_answer="approve", base_current=False)
        self.assertEqual((action.rule, action.to), ("B3", "batch"))
        self.assertEqual(action.arguments["members_to"], "batch")

    def test_advice_about_an_ended_agent_does_not_stop_the_next_one(self) -> None:
        advice = Fact("stop", observed_at=NOW, basis="request/r-1/start_agent:builder/e3/-/a1")
        (action,) = decide_one(subject("build"), agent_advice=advice)
        self.assertEqual((action.rule, action.kind), ("R12", ActionKind.START_AGENT))


class BudgetTest(unittest.TestCase):
    def test_machine_failures_wait_longer_each_time(self) -> None:
        for count, delay in ((1, 60), (2, 120)):
            item = subject("gate", work=tuple(ended(n, NOW) for n in range(1, count + 1)))
            (early,) = decide_one(item, NOW + delay - 1)
            (later,) = decide_one(item, NOW + delay)
            self.assertEqual((early.kind, early.check_at), (ActionKind.WAIT, NOW + delay))
            self.assertEqual((later.kind, later.key), (ActionKind.RUN, f"{GATE_KEY}{count + 1}"))

    def test_failure_before_the_clock_was_set_back_does_not_hold_the_next_try(self) -> None:
        (action,) = decide_one(subject("gate", work=(ended(1, NOW + 86400),)))
        self.assertEqual((action.kind, action.key), (ActionKind.RUN, f"{GATE_KEY}2"))

    def test_untried_place_goes_first(self) -> None:
        item = subject("gate", work=(ended(1, NOW - 100, offer="machine-a/account-a"),))
        (action,) = decide_one(item)
        self.assertEqual(action.arguments["offer"]["machine"], "machine-b")

    def test_place_closed_by_its_provider_is_not_offered(self) -> None:
        work = (
            ended(1, NOW - 900, offer="machine-a/account-a", not_before=NOW + 50),
            ended(2, NOW - 900, offer="machine-b/account-a", not_before=NOW + 70),
        )
        (wait,) = decide_one(subject("gate", work=work))
        self.assertEqual((wait.kind, wait.check_at), (ActionKind.WAIT, NOW + 50))

    def test_closed_provider_spends_no_attempt_and_the_next_place_goes_at_once(self) -> None:
        work = tuple(ended(n, NOW, offer="machine-a/account-a", not_before=NOW + 5000) for n in range(1, 5))
        (action,) = decide_one(subject("gate", work=work))
        self.assertEqual((action.kind, action.key), (ActionKind.RUN, f"{GATE_KEY}5"))
        self.assertEqual(action.arguments["offer"]["machine"], "machine-b")

    def test_provider_time_already_past_spends_the_attempt(self) -> None:
        work = tuple(ended(n, NOW - 9000, not_before=NOW - 9000) for n in (1, 2, 3))
        (action,) = decide_one(subject("gate", work=work))
        self.assertEqual((action.kind, action.to), (ActionKind.MOVE, "escalated"))

    def test_spent_attempts_escalate_without_costing_a_rework(self) -> None:
        item = subject("gate", reworks=1, work=tuple(ended(n, NOW - 9000) for n in (1, 2, 3)))
        (action,) = decide_one(item)
        self.assertEqual((action.kind, action.to), (ActionKind.MOVE, "escalated"))
        self.assertIn("machine lost", action.reason)

    def test_third_return_asks_a_person(self) -> None:
        (second,) = decide_one(subject("gate", reworks=1), gate_result="failed")
        (third,) = decide_one(subject("gate", reworks=2), gate_result="failed")
        self.assertEqual((second.to, third.to), ("rework", "escalated"))

    def test_endless_movement_asks_a_person(self) -> None:
        (action,) = decide_one(subject("gate", moves=40), gate_result="passed")
        self.assertEqual(action.to, "escalated")

    def test_merged_batch_is_never_sent_back_for_moving_too_often(self) -> None:
        batch = subject("after", kind="batch", id="b-1", moves=40)
        (action,) = decide_one(batch, after_declared=True)
        self.assertEqual((action.kind, action.arguments["job"]), (ActionKind.RUN, "after"))

    def test_move_that_keeps_failing_alerts_instead_of_moving(self) -> None:
        moves = tuple(
            Work(f"m{n}", "move:batch", 3, "-", n, WorkStatus.FAILED, ended_at=NOW - 9000) for n in (1, 2, 3)
        )
        (action,) = decide_one(subject("gate", work=moves), gate_result="passed", review_missing=[])
        self.assertEqual(action.kind, ActionKind.ALERT)


class OpenWorkTest(unittest.TestCase):
    running = Work("w", "run:gate", 3, COMMIT, 1, lease_until=NOW + 10)

    def test_running_job_is_not_started_again(self) -> None:
        (wait,) = decide_one(subject("gate", work=(self.running,)))
        self.assertEqual((wait.kind, wait.check_at), (ActionKind.WAIT, NOW + 70))

    def test_work_is_lost_only_after_lease_and_grace(self) -> None:
        item = subject("gate", work=(self.running,))
        (before,) = decide_one(item, NOW + 69)
        (after,) = decide_one(item, NOW + 70)
        self.assertEqual((before.kind, after.kind), (ActionKind.WAIT, ActionKind.CLOSE_WORK))
        self.assertEqual(after.arguments["work"], "w")

    def test_work_about_an_old_commit_stops_before_the_new_one_starts(self) -> None:
        (action,) = decide_one(subject("gate", commit=OTHER_COMMIT, work=(self.running,)))
        self.assertEqual(action.kind, ActionKind.STOP_WORK)

    def test_leaving_a_stage_stops_its_work_once(self) -> None:
        item = subject("gate", work=(self.running,))
        (stop,) = decide_one(item, cancel_requested=True)
        (wait,) = decide_one(replace(item, issued=frozenset({stop.key})), cancel_requested=True)
        self.assertEqual((stop.kind, wait.kind), (ActionKind.STOP_WORK, ActionKind.WAIT))
        self.assertIn("cancel.requested", stop.reason)

    def test_deadline_stops_the_work_and_says_so(self) -> None:
        item = subject("gate", work=(replace(self.running, lease_until=NOW + 99999),))
        (action,) = decide_one(item, NOW + 150 * 60)
        self.assertEqual(action.kind, ActionKind.STOP_WORK)
        self.assertIn("more than 9000 s in gate", action.reason)

    def test_work_that_ignores_the_stop_after_the_deadline_is_told_once(self) -> None:
        item = subject("gate", work=(replace(self.running, lease_until=NOW + 99999),))
        deadline = NOW + 150 * 60
        (stop,) = decide_one(item, deadline, cancel_requested=True)
        item = replace(item, issued=frozenset({stop.key}))
        (wait,) = decide_one(item, deadline, cancel_requested=True)
        (alert,) = decide_one(item, wait.check_at, cancel_requested=True)
        self.assertEqual((wait.kind, wait.check_at), (ActionKind.WAIT, deadline + 60))
        self.assertEqual((alert.kind, alert.reason), (ActionKind.ALERT, "waiting for run:gate to end"))
        told = replace(item, issued=item.issued | {alert.key})
        (after,) = decide_one(told, wait.check_at, cancel_requested=True)
        self.assertEqual(after.kind, ActionKind.WAIT)

    def test_work_of_a_stage_already_left_is_stopped(self) -> None:
        (action,) = decide_one(subject("gate", entry=4, work=(self.running,)), gate_result="passed")
        self.assertEqual((action.kind, action.arguments["work"]), (ActionKind.STOP_WORK, "w"))

    def test_merge_is_never_interrupted(self) -> None:
        merge = Work("w", "merge:base", 3, COMMIT, 1, lease_until=NOW + 9000)
        item = subject("merge", kind="batch", work=(merge,))
        (moved_base,) = decide_one(item, approval_answer="approve", base_current=False)
        (deadline,) = decide_one(item, NOW + 1801, approval_answer="approve", base_current=True)
        self.assertEqual((moved_base.kind, deadline.kind), (ActionKind.WAIT, ActionKind.WAIT))

    def test_each_missing_reviewer_starts_once(self) -> None:
        item = subject("review")
        missing = {"gate_result": "passed", "review_missing": ["image", "code"]}
        actions = decide_one(item, **missing)
        self.assertEqual([action.arguments["item"] for action in actions], ["code", "image"])
        code = Work(actions[0].key, "start_agent:reviewer:code", 3, COMMIT, 1)
        (second,) = decide_one(replace(item, work=(code,)), **missing)
        self.assertEqual(second.arguments["item"], "image")


class CapacityTest(unittest.TestCase):
    def test_two_places_start_the_first_two_and_explain_the_rest(self) -> None:
        items = [queued(number) for number in range(1, 6)]
        random.Random(3).shuffle(items)
        actions = decide_queue(*items)
        started = [action.subject for action in actions if action.kind is ActionKind.START_AGENT]
        waits = [action for action in actions if action.kind is ActionKind.WAIT]
        self.assertEqual(started, ["request/r-1", "request/r-2"])
        self.assertEqual(len(waits), 3)
        self.assertTrue(all("account:account-a is full (2)" in wait.reason for wait in waits))
        self.assertIn("limit/account:account-a", waits[0].wake_on)

    def test_places_in_use_by_others_are_counted(self) -> None:
        (wait,) = decide_queue(queued(1), reserved={"account:account-a": 2})
        self.assertEqual(wait.kind, ActionKind.WAIT)

    def test_disabled_or_unknown_account_is_never_used(self) -> None:
        for limit in (Fact(0, observed_at=NOW, reason="disabled"), UNKNOWN):
            (wait,) = decide_queue(queued(1), facts={"limit/account:account-a": limit})
            self.assertEqual(wait.kind, ActionKind.WAIT)
            self.assertIn(limit.reason, wait.reason)

    def test_limit_that_is_not_a_number_is_not_free(self) -> None:
        (wait,) = decide_queue(
            queued(1), facts={"limit/account:account-a": Fact(float("nan"), observed_at=NOW)}
        )
        self.assertIn("limit of account:account-a is not known", wait.reason)

    def test_offer_that_does_not_say_what_it_uses_is_never_taken(self) -> None:
        for uses in (
            {},
            {"uses": None},
            {"uses": {"machine:machine-a": 1.5}},
            {"uses": {"machine:machine-a": -1}},
        ):
            offers = {"offers/builder/default": Fact([{"id": "a", **uses}], observed_at=NOW)}
            (wait,) = decide_queue(queued(1), facts=offers)
            self.assertIn("whole amounts in uses", wait.reason)

    def test_builders_in_one_area_take_turns(self) -> None:
        _, overlap = decide_queue(queued(1, areas=("ui",)), queued(2, areas=("ui",)))
        _, undeclared = decide_queue(queued(1, areas=()), queued(2, areas=()))
        self.assertIn("overlaps", overlap.reason)
        self.assertIn("not proven apart", undeclared.reason)

    def test_priority_then_returned_work_goes_first(self) -> None:
        items = (queued(1), queued(2, round=2), queued(3, priority=-1))
        actions = decide_queue(*items, reserved={"account:account-a": 1})
        self.assertEqual(actions[0].subject, "request/r-3")
        actions = decide_queue(*items[:2], reserved={"account:account-a": 1})
        self.assertEqual(actions[0].subject, "request/r-2")

    def test_started_request_goes_first_only_at_equal_priority(self) -> None:
        one_place = {"account:account-a": 1}
        self.assertEqual(decide_queue(queued(1), returned(2), reserved=one_place)[0].subject, "request/r-2")
        urgent = queued(1, priority=-1)
        self.assertEqual(decide_queue(urgent, returned(2), reserved=one_place)[0].subject, "request/r-1")
        failed = returned(2, has_started=False, reason="launch")
        self.assertEqual(decide_queue(queued(1), failed, reserved=one_place)[0].subject, "request/r-1")


class OpenRequestsTest(unittest.TestCase):
    LIMIT = "limit/open_requests:web-shop"

    def starts(self, *items: Subject, limit: int = 1, **state: Any) -> tuple[list[str], list[Action]]:
        places = {name: Fact(9, observed_at=NOW) for name in PLACES if name.startswith("limit/")}
        facts = {**places, self.LIMIT: Fact(limit, observed_at=NOW)}
        actions = decide_queue(*items, facts=facts, **state)
        waits = [action for action in actions if action.kind is ActionKind.WAIT]
        return [action.subject for action in actions if action not in waits], waits

    def test_one_decision_opens_no_more_than_the_limit(self) -> None:
        started, waits = self.starts(*(queued(number) for number in range(1, 5)), limit=2)
        self.assertEqual(started, ["request/r-1", "request/r-2"])
        self.assertIn("open_requests:web-shop is full (2)", waits[0].reason)
        self.assertIn(self.LIMIT, waits[0].wake_on)

    def test_open_requests_of_before_are_counted(self) -> None:
        self.assertEqual(self.starts(queued(1), reserved={"open_requests:web-shop": 1})[0], [])

    def test_started_request_is_never_blocked_and_takes_no_place(self) -> None:
        items = (queued(1), returned(2), returned(3))
        started, _ = self.starts(*items, reserved={"open_requests:web-shop": 5})
        self.assertEqual(started, ["request/r-2", "request/r-3"])
        self.assertEqual(self.starts(queued(1), returned(2))[0], ["request/r-2", "request/r-1"])

    def test_start_that_never_ran_still_needs_a_place(self) -> None:
        failed = returned(1, has_started=False, reason="launch")
        self.assertEqual(self.starts(failed, reserved={"open_requests:web-shop": 1})[0], [])

    def test_without_the_limit_a_recorded_decision_is_the_same_as_before(self) -> None:
        (action,) = decide_queue(queued(1))
        self.assertNotIn("holds", action.arguments)

    def test_reviewer_needs_no_place_among_the_open_requests(self) -> None:
        facts = PLACES | {self.LIMIT: Fact(0, observed_at=NOW)}
        item = subject("review")
        known = facts | facts_about(item, gate_result="passed", review_missing=["code"])
        (action,) = decide(FLOW, State((item,)), known, NOW)
        self.assertEqual(action.arguments["job"], "reviewer")


class FailureEventTest(unittest.TestCase):
    def test_incomplete_evidence_is_taken_again_and_never_shown_for_approval(self) -> None:
        # The job reports no result when a declared variant is missing, so the fact stays absent.
        (action,) = decide_one(subject("evidence", kind="batch"), base_current=True)
        self.assertEqual((action.rule, action.arguments["job"]), ("B12", "evidence"))

    def test_culprit_goes_to_rework_and_the_others_back_to_the_batch(self) -> None:
        item = subject("isolate", kind="batch")
        (action,) = decide_one(item, isolation_result="found", isolation_culprits=["r-2"])
        self.assertEqual((action.to, action.arguments["returned"]), ("closed", ["r-2"]))
        self.assertEqual(
            (action.arguments["returned_to"], action.arguments["members_to"]), ("rework", "batch")
        )

    def test_culprit_found_in_an_earlier_stay_is_not_blamed_again(self) -> None:
        earlier = Fact(["r-9"], observed_at=NOW, basis="e1")
        (action,) = decide_one(
            subject("isolate", kind="batch"), isolation_result="base_broken", isolation_culprits=earlier
        )
        self.assertEqual((action.to, action.arguments["returned"]), ("closed", []))

    def test_unknown_culprit_closes_nothing(self) -> None:
        item = subject("isolate", kind="batch")
        (wait,) = decide_one(item, isolation_result="found", isolation_culprits=UNKNOWN)
        self.assertEqual(wait.kind, ActionKind.WAIT)

    def test_unproven_leftovers_alert_and_delete_nothing(self) -> None:
        (action,) = decide_one(subject("main"), leftovers_proven=0, leftovers_unproven=2)
        self.assertEqual(action.kind, ActionKind.ALERT)

    def test_merged_is_believed_only_from_git(self) -> None:
        (wait,) = decide_one(subject("batch"), gate_result="passed", git_merged=False)
        self.assertEqual(wait.kind, ActionKind.WAIT)

    def test_deadline_without_an_exit_alerts_once(self) -> None:
        item = subject("batch")
        late = NOW + 3600
        (alert,) = decide_one(item, late, gate_result="passed")
        (wait,) = decide_one(replace(item, issued=frozenset({alert.key})), late, gate_result="passed")
        self.assertEqual((alert.kind, wait.kind), (ActionKind.ALERT, ActionKind.WAIT))
        self.assertGreater(wait.check_at, late)

    def test_overtime_tells_the_agent_without_stopping_it(self) -> None:
        work = Work("w", "start_agent:builder", 3, "-", 1, lease_until=NOW + 99999)
        actions = decide_one(subject("build", work=(work,)), NOW + 150 * 60)
        self.assertEqual([action.kind for action in actions], [ActionKind.NOTIFY, ActionKind.WAIT])

    def test_every_true_rule_about_a_machine_acts_once_per_episode(self) -> None:
        item = Subject("machine", "machine-a", "watching")
        found = {"machine_idle": "work_waiting", "storage_low": True, "machine_leftovers": 1}
        actions = decide_one(item, **found)
        self.assertEqual([action.rule for action in actions], ["W2", "W3", "W5"])
        again = replace(item, issued=frozenset({actions[0].key}))
        self.assertEqual([action.rule for action in decide_one(again, **found)], ["W3", "W5"])

    def test_each_clean_up_that_gives_up_is_told_in_each_episode(self) -> None:
        keys = set()
        for episode in ("episode-a", "episode-b"):
            work = tuple(
                Work(f"{job}{n}", f"clean_up:{job}", 1, episode, n, WorkStatus.FAILED, ended_at=NOW - 9000)
                for job in ("leftovers", "storage")
                for n in (1, 2, 3)
            )
            item = Subject("machine", "machine-a", "watching", work=work)
            low, left = (Fact(value, observed_at=NOW, basis=episode) for value in (True, 1))
            actions = decide_one(item, storage_low=low, machine_leftovers=left)
            self.assertEqual({action.kind for action in actions}, {ActionKind.ALERT})
            keys |= {action.key for action in actions}
        self.assertEqual(len(keys), 4)

    def test_question_names_who_may_answer(self) -> None:
        (action,) = decide_one(subject("approval", kind="batch"), base_current=True)
        self.assertEqual((action.kind, action.arguments["people"]), (ActionKind.ASK_PERSON, ["owner"]))
        self.assertEqual(action.arguments["choices"], ["approve", "reject"])
        self.assertIn(COMMIT, action.key)

    def test_an_answer_that_leads_nowhere_is_not_offered(self) -> None:
        for result, choices in (("passed", ["retry", "accept", "cancel"]), ("failed", ["retry", "cancel"])):
            with self.subTest(result):
                (action,) = decide_one(subject("escalated"), gate_result=result)
                self.assertEqual(action.arguments["choices"], choices)
        for stage, choices in (
            ("escalated", ["retry", "cancel"]),
            ("unfinished", ["retry", "accept", "cancel"]),
        ):
            with self.subTest(stage):
                (action,) = decide_one(subject(stage, kind="batch"))
                self.assertEqual(action.arguments["choices"], choices)

    def test_queue_wait_names_open_dependencies(self) -> None:
        (wait,) = decide_one(
            queued(1),
            plan_status="accepted",
            dependencies_open=["request/r-0"],
            dependencies_cancelled=[],
            hold_requested=False,
        )
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertIn("dependencies.open", wait.reason)
        self.assertIn("request/r-0", wait.reason)

    def test_backlog_wait_names_hold_requested(self) -> None:
        (wait,) = decide_one(subject("backlog"), hold_requested=True)
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertIn("hold.requested", wait.reason)

    def test_batch_wait_explains_waiting_for_grouping(self) -> None:
        (wait,) = decide_one(subject("batch"), gate_result="passed")
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertNotIn("no rule of", wait.reason)
        self.assertIn("batch", wait.reason)

    def test_exhausted_wait_keeps_wake_on_keys(self) -> None:
        item = queued(1)
        late = item.since + 14400
        reserved = {"account:account-a": 2}
        fresh = {key: replace(fact, observed_at=late) for key, fact in PLACES.items()}
        facts = fresh | facts_about(item, plan_status="accepted", dependencies_open=[])
        (alert,) = decide(FLOW, State((item,), reserved=reserved), facts, late)
        self.assertEqual(alert.kind, ActionKind.ALERT)
        told = replace(item, issued=frozenset({alert.key}))
        (wait,) = decide(FLOW, State((told,), reserved=reserved), facts, late)
        self.assertEqual(wait.kind, ActionKind.WAIT)
        self.assertIn("limit/account:account-a", wait.wake_on)


if __name__ == "__main__":
    unittest.main()

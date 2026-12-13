"""The engine running against a pretend factory: whole path, crashes, leases, observe mode, explain and replay."""

import sqlite3
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from unittest import mock

from astronous.common.errors import AdapterError, ConfigError
from astronous.engine.actions import ActionKind, Outcome, OutcomeStatus
from astronous.engine.database import open_database
from astronous.engine.flow_parser import parse_flow
from astronous.engine.history import explain, replay
from astronous.engine.journal import Mode
from astronous.engine.runner import Runner
from astronous.engine.state.transitions import Order
from tests.unit.engine_world import FLOW, World

COMMIT = "c" * 40


class RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.world = World()
        self.addCleanup(lambda: self.world.connection.close())

    def settle(self, runner: Runner, cycles: int = 6) -> None:
        for _ in range(cycles):
            runner.cycle()

    def finish(
        self, runner: Runner, job: str, status: OutcomeStatus = OutcomeStatus.DONE, reason: str = ""
    ) -> None:
        """End every open start of a job, as a worker would report it."""
        for action in self.world.starts(job):
            runner.report(Outcome(action.key, status, self.world.now, reason))

    def know(self, runner: Runner, key: str, value: object, basis: str, evidence: str = "") -> None:
        self.world.know(key, value, basis, evidence)
        runner.changed([key])

    def deliver(self, runner: Runner) -> None:
        """Take the request `r-1` from the queue to the gate."""
        self.settle(runner)
        self.world.commit_on("r-1", COMMIT)
        self.finish(runner, "builder")
        self.know(runner, "request/r-1/delivery.status", "delivered", "r1")
        self.settle(runner)


class WholePathTest(RunnerTest):
    def test_request_reaches_main_through_every_stage(self) -> None:
        self.world.add_request("r-1")
        runner = self.world.runner()
        self.deliver(runner)
        self.finish(runner, "gate")
        self.know(runner, "request/r-1/review.missing", ["code"], COMMIT)
        self.know(runner, "request/r-1/gate.result", "passed", COMMIT, "request:r-1")
        self.settle(runner)
        self.finish(runner, "reviewer")
        self.know(runner, "request/r-1/review.missing", [], COMMIT)
        self.know(runner, "request/r-1/review.result", "approve", COMMIT, "request:r-1")
        self.settle(runner)
        self.assertEqual(self.world.requests["r-1"].stage, "batch")
        self.pass_batch(runner)
        self.assertEqual(self.world.requests["r-1"].stage, "main")
        self.assertEqual(self.world.batches["b-1"].stage, "main")
        expected = ["R6", "R16", "R17", "W1", "B6", "B4", "B9", "B7", "B12", "B10", "B18", "B16", "B19", "B2"]
        self.assertEqual(self.world.rules(), expected)
        moves = [
            entry.action.rule for entry in explain(self.world.connection, "request/r-1") if entry.action.to
        ]
        self.assertEqual(moves, ["R6", "R7", "R15", "R20", "R2"])

    def pass_batch(self, runner: Runner) -> None:
        self.know(runner, "repository/web-shop/batch_plan.ready", ["r-1"], "plan-1")
        self.settle(runner)
        self.finish(runner, "assemble")
        self.world.batches["b-1"].commit = "d" * 40
        self.know(runner, "batch/b-1/assembly.result", "passed", "e1", "batch:b-1")
        self.world.know("batch/b-1/base.current", True, "d" * 40)
        for job in ("tests", "evidence"):
            self.settle(runner)
            self.finish(runner, job)
            self.know(runner, f"batch/b-1/{job}.result", "passed", "d" * 40, "batch:b-1")
        self.settle(runner)
        self.assertEqual(self.world.batches["b-1"].stage, "approval")
        self.know(runner, "batch/b-1/approval.answer", "approve", "d" * 40)
        self.settle(runner)
        self.world.merge("b-1")
        self.finish_merge(runner)
        runner.wake(["request/r-1", "batch/b-1"])
        self.settle(runner)

    def finish_merge(self, runner: Runner) -> None:
        merge = next(action for action in self.world.performed if action.kind is ActionKind.MERGE)
        self.assertEqual(merge.arguments["commit"], "d" * 40)
        self.assertTrue(runner.report(Outcome(merge.key, OutcomeStatus.DONE, self.world.now)))

    def test_new_commit_during_review_returns_to_the_gate(self) -> None:
        self.world.add_request("r-1")
        runner = self.world.runner()
        self.deliver(runner)
        self.finish(runner, "gate")
        self.know(runner, "request/r-1/review.missing", ["code"], COMMIT)
        self.know(runner, "request/r-1/gate.result", "passed", COMMIT, "request:r-1")
        self.settle(runner)
        self.finish(runner, "reviewer")
        self.world.commit_on("r-1", "e" * 40)
        runner.wake(["request/r-1"])
        self.settle(runner)
        self.assertEqual(self.world.requests["r-1"].stage, "gate")
        self.assertEqual(
            [start.arguments["commit"] for start in self.world.starts("gate")], [COMMIT, "e" * 40]
        )


class NeverTwoAgentsTest(RunnerTest):
    def setUp(self) -> None:
        super().setUp()
        self.world.add_request("r-1")

    def test_deciding_again_starts_nothing_new(self) -> None:
        runner = self.world.runner()
        for _ in range(5):
            runner.wake(["request/r-1"])
            runner.cycle()
        self.assertEqual(len(self.world.starts("builder")), 1)

    def test_restart_after_launch_adopts_the_agent(self) -> None:
        self.settle(self.world.runner())
        self.settle(self.world.runner())
        self.assertEqual(len(self.world.starts("builder")), 1)

    def test_crash_between_record_and_launch_launches_once(self) -> None:
        self.world.failures = [KeyboardInterrupt()]  # type: ignore[list-item]
        with self.assertRaises(KeyboardInterrupt):
            self.world.runner().cycle()
        self.assertEqual(self.world.starts("builder"), [])
        self.settle(self.world.runner())
        self.assertEqual(len(self.world.starts("builder")), 1)
        self.assertEqual(self.world.requests["r-1"].stage, "build")

    def test_crash_between_launch_and_record_adopts_the_agent(self) -> None:
        self.settle(self.world.runner())
        with self.world.connection as connection:
            connection.execute("UPDATE engine_orders SET status = 'ordered', lease_until = 0")
        self.settle(self.world.runner())
        self.assertEqual(len(self.world.starts("builder")), 1)

    def test_lost_worker_is_replaced_only_after_lease_and_grace(self) -> None:
        runner = self.world.runner()
        self.settle(runner)
        first = self.world.starts("builder")[0]
        self.world.now += 659
        self.settle(runner)
        self.assertEqual(len(self.world.starts("builder")), 1)
        self.world.now += 1
        self.settle(runner)
        self.world.now += 60
        self.settle(runner)
        starts = self.world.starts("builder")
        self.assertEqual(len(starts), 2)
        self.assertEqual(starts[1].arguments["session"], "session-a")
        self.assertFalse(runner.report(Outcome(first.key, OutcomeStatus.DONE, self.world.now)))

    def test_heartbeat_keeps_every_agent_of_a_machine_with_one_write(self) -> None:
        for number in range(2, 9):
            self.world.add_request(f"r-{number}")
        runner = self.world.runner()
        self.settle(runner)
        before = self.world.connection.total_changes
        self.assertEqual(runner.renew("machine-a", self.world.now + 5000), 8)
        self.assertEqual(self.world.connection.total_changes - before, 8)
        self.world.now += 3000
        self.settle(runner)
        self.assertEqual(len(self.world.starts("builder")), 8)

    def test_launch_that_fails_tries_again_later(self) -> None:
        self.world.failures = [AdapterError("the program is missing; token hunter2")]
        runner = self.world.runner()
        self.settle(runner)
        self.assertEqual(self.world.starts("builder"), [])
        self.world.now += 60
        self.settle(runner)
        self.assertEqual(len(self.world.starts("builder")), 1)
        (failed, *_) = explain(self.world.connection, "request/r-1")
        self.assertEqual(failed.outcomes[0].reason, "the program is missing; token ***")

    def test_defect_in_an_executor_is_settled_instead_of_repeated(self) -> None:
        self.world.failures = [ZeroDivisionError("bug")]
        runner = self.world.runner()
        runner.cycle()
        runner.cycle()
        self.assertEqual(self.world.starts("builder"), [])
        self.world.now += 60
        self.settle(runner)
        self.assertEqual([start.key[-2:] for start in self.world.starts("builder")], ["a1"])


class LateOrderTest(RunnerTest):
    """Orders whose launch failed half way, when something else happened before they were settled."""

    def setUp(self) -> None:
        super().setUp()
        self.world.add_request("r-1")

    def test_agent_stopped_before_its_launch_was_settled_never_starts(self) -> None:
        self.world.failures = [ZeroDivisionError("bug")]
        runner = self.world.runner()
        runner.cycle()
        self.know(runner, "request/r-1/cancel.requested", True, "")
        self.settle(runner)
        self.world.now += 60
        self.settle(runner)
        self.assertEqual(self.world.starts("builder"), [])
        self.assertEqual(self.world.requests["r-1"].stage, "cancelled")

    def test_job_of_a_stage_left_during_a_restart_never_starts(self) -> None:
        self.deliver(self.world.runner())
        with self.world.connection as connection:
            connection.execute("UPDATE engine_orders SET status = 'ordered' WHERE kind = 'run'")
        self.world.launched.clear()
        self.world.move("r-1", Order("cancelled", "a person asked"))
        self.settle(self.world.runner())
        self.assertEqual(len(self.world.starts("gate")), 1)

    def test_question_that_was_not_delivered_is_asked_again(self) -> None:
        self.world.know("request/r-1/plan.status", "refused", "r1")
        self.world.failures = [AdapterError("the mail server is down")]
        runner = self.world.runner()
        self.settle(runner)
        self.assertEqual(self.world.performed, [])
        self.world.now += 60
        self.settle(runner)
        self.assertEqual(self.world.rules(), ["R25"])


class StaleTest(RunnerTest):
    def test_order_about_a_request_that_changed_is_dropped_and_given_again(self) -> None:
        self.world.add_request("r-1")
        self.world.commit_on("r-1", COMMIT)
        runner = self.world.runner()
        mover = runner._ports.movers["request"]
        with mock.patch.object(type(mover), "perform", self.commit_meanwhile(type(mover).perform)):
            runner.cycle()
        self.assertEqual(self.world.starts("builder"), [])
        self.settle(runner)
        (start,) = self.world.starts("builder")
        self.assertEqual((start.arguments["commit"], start.key[-2:]), ("f" * 40, "a1"))

    def commit_meanwhile(self, perform: Callable[..., Outcome]) -> Callable[..., Outcome]:
        def changed(*arguments: object) -> Outcome:
            self.world.commit_on("r-1", "f" * 40)
            return perform(*arguments)

        return changed


class CapacityTest(RunnerTest):
    def test_freed_place_goes_to_the_next_request(self) -> None:
        self.world.offer_places("builder", limit=1)
        for number in range(1, 4):
            self.world.add_request(f"r-{number}")
        runner = self.world.runner()
        self.settle(runner)
        self.assertEqual([start.subject for start in self.world.starts("builder")], ["request/r-1"])
        runner.report(
            Outcome(self.world.starts("builder")[0].key, OutcomeStatus.FAILED, self.world.now, not_before=0)
        )
        self.settle(runner)
        self.assertEqual(
            [start.subject for start in self.world.starts("builder")], ["request/r-1", "request/r-2"]
        )


class CollectorTest(RunnerTest):
    def test_collector_that_breaks_or_says_nothing_leaves_only_its_facts_unknown(self) -> None:
        silent = mock.Mock(**{"collect.return_value": None})
        for number, broken in enumerate((None, silent), start=1):
            self.world.add_request(f"r-{number}")
            runner = self.world.runner()
            runner._ports = replace(
                runner._ports, collectors={**runner._ports.collectors, "requests": broken}
            )
            self.settle(runner)
            (wait,) = explain(self.world.connection, f"request/r-{number}")
            self.assertIn("dependencies.cancelled is unknown: collector requests failed", wait.action.reason)
            self.assertNotIn("plan.status", wait.action.reason)


class ObserveTest(RunnerTest):
    def test_observe_decides_and_performs_nothing(self) -> None:
        self.world.add_request("r-1")
        runner = self.world.runner(active=frozenset())
        self.settle(runner)
        self.world.now += 1801
        self.settle(runner)
        self.assertEqual(self.world.performed, [])
        self.assertEqual(self.world.requests["r-1"].stage, "queue")
        (entry,) = explain(self.world.connection, "request/r-1")
        self.assertEqual((entry.mode, entry.action.kind), (Mode.OBSERVE, ActionKind.START_AGENT))

    def test_what_was_only_observed_does_not_block_the_real_action(self) -> None:
        self.world.add_request("r-1")
        self.settle(self.world.runner(active=frozenset()))
        self.settle(self.world.runner())
        self.assertEqual(len(self.world.starts("builder")), 1)

    def test_starting_work_without_being_able_to_stop_it_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "stop_work"):
            self.world.runner(active=frozenset({ActionKind.START_AGENT, ActionKind.MOVE}))

    def test_active_kind_without_an_executor_is_refused(self) -> None:
        runner = self.world.runner()
        with self.assertRaisesRegex(ConfigError, "no executor for alert"):
            ports = replace(runner._ports, executors={})
            Runner(FLOW, self.world.runner(frozenset({ActionKind.ALERT}))._journal, ports, lambda: 0.0)


class JournalTest(RunnerTest):
    def test_explain_names_the_rule_the_facts_and_the_end(self) -> None:
        self.world.add_request("r-1")
        runner = self.world.runner()
        self.settle(runner)
        started, waiting = explain(self.world.connection, "request/r-1")
        self.assertEqual((started.action.rule, started.outcomes[0].status), ("R6", OutcomeStatus.STARTED))
        self.assertIn("plan.status is accepted", started.action.reason)
        self.assertIn("request/r-1/plan.status", started.action.facts)
        self.assertIn("start_agent:builder is running", waiting.action.reason)

    def test_old_decision_replays_the_same_after_the_flow_changed(self) -> None:
        self.world.add_request("r-1")
        self.settle(self.world.runner())
        changed = parse_flow(FLOW.source.replace("deadline: 4h", "deadline: 1h"))
        self.assertNotEqual(changed.hash, FLOW.hash)
        cycles = [row[0] for row in self.world.connection.execute("SELECT id FROM engine_cycles")]
        self.assertGreater(len(cycles), 1)
        for cycle in cycles:
            self.assertTrue(replay(self.world.connection, cycle).matches)

    def test_unchanged_wait_is_written_once(self) -> None:
        self.world.add_request("r-1")
        runner = self.world.runner()
        self.settle(runner)
        count = "SELECT count(*) FROM engine_cycles"
        before = self.world.connection.execute(count).fetchone()
        for _ in range(5):
            runner.wake(["request/r-1"])
            runner.cycle()
        self.assertEqual(self.world.connection.execute(count).fetchone(), before)

    def test_cycle_is_written_whole_or_not_at_all(self) -> None:
        self.world.add_request("r-1")
        self.world.connection.isolation_level = None
        runner = self.world.runner()
        self.world.connection.execute("DROP TABLE engine_decisions")
        self.world.connection.execute("CREATE TABLE engine_decisions (wrong)")
        with self.assertRaises(sqlite3.OperationalError):
            runner.cycle()
        orders = self.world.connection.execute("SELECT count(*) FROM engine_orders").fetchone()
        self.assertEqual(orders[0], 0)

    def test_full_disk_is_named_and_the_request_goes_on_when_there_is_room(self) -> None:
        self.world.add_request("r-1")
        runner = self.world.runner()
        connection = self.world.connection
        (pages,) = connection.execute("PRAGMA page_count").fetchone()
        connection.execute(f"PRAGMA max_page_count = {pages}")
        with self.assertRaisesRegex(sqlite3.OperationalError, "disk is full"):
            runner.cycle()
        self.assertEqual(self.world.performed, [])
        connection.execute("PRAGMA max_page_count = 100000")
        self.settle(runner)
        self.assertEqual(len(self.world.starts("builder")), 1)

    def test_orders_survive_closing_the_database(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state" / "engine.db"
            world = World(open_database(path))
            world.add_request("r-1")
            self.settle(world.runner())
            world.connection.close()
            world.connection = open_database(path)
            self.settle(world.runner())
            self.assertEqual(len(world.starts("builder")), 1)
            world.connection.close()


class ScaleTest(RunnerTest):
    def test_cycle_with_nothing_due_reads_no_subject(self) -> None:
        self.world.offer_places("builder", limit=0)
        for number in range(1200):
            self.world.add_request(f"r-{number}")
        runner = self.world.runner()
        self.settle(runner, 4)
        self.assertEqual(self.world.loads, [500, 500, 201])
        runner.cycle()
        self.assertEqual(len(self.world.loads), 3)
        runner.changed(["limit/account:account-a"])
        runner.cycle()
        self.assertEqual(self.world.loads[3:], [50])


if __name__ == "__main__":
    unittest.main()

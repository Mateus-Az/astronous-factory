"""Behavior of the request state: allowed moves, proof from Git, recovery, dependencies and storage."""

import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest import mock

from astronous.common.errors import ConfigError, StateError
from astronous.engine.state import cli
from astronous.engine.state.evidence import Evidence
from astronous.engine.state.executions import (
    Failure,
    finish_execution,
    recover,
    start_execution,
)
from astronous.engine.state.git import Repository, Tip
from astronous.engine.state.model import (
    Branch,
    Execution,
    ExecutionStatus,
    Facts,
    Request,
    from_record,
    to_record,
)
from astronous.engine.state.processes import is_process_alive, process_handle
from astronous.engine.state.queue import Dependencies, Situation, find_blocker, list_queue
from astronous.engine.state.settings import load_settings, parse_settings
from astronous.engine.state.store import RequestStore
from astronous.engine.state.tracker import NewRequest, Tracker
from astronous.engine.state.transitions import Order, enter, fail_execution, follow_git, transition

SETTINGS = parse_settings({})
NOW = 1000.0
COMMIT = "a" * 40
NOT_MERGED = Branch("work/one", COMMIT, "b" * 40, COMMIT, 1, 1, False, "1 commit(s) missing from main")
MERGED = replace(NOT_MERGED, ahead=0, missing=0, merged=True, merge_reason="in the base")


def request_in(stage: str, **changes: object) -> Request:
    return replace(Request("one", stage, NOT_MERGED, since=NOW, evidence_after=NOW), **changes)


def verdict(written_at: float = NOW + 1, **content: object) -> Evidence:
    content = {"commit": COMMIT, "round": 1, "verdict": "APPROVE", **content}
    return Evidence("verdict.json", written_at, json.dumps(content))


def move(request: Request, to: str, *evidence: Evidence, reason: str = "", **facts: object) -> Request:
    return transition(SETTINGS, request, Order(to, reason, evidence), Facts(NOW + 10, **facts))


def fail(request: Request, now: float = NOW) -> Request:
    return fail_execution(SETTINGS, request, Failure("checker", "quota"), Facts(now))


class TransitionTest(unittest.TestCase):
    def test_move_outside_the_flow_is_refused_and_lists_the_allowed_ones(self) -> None:
        with self.assertRaisesRegex(
            StateError, "from queue a request goes to backlog, plan, build, cancelled"
        ):
            move(request_in("queue"), "batch")

    def test_move_records_where_when_and_which_commit(self) -> None:
        moved = move(request_in("build"), "gate")
        entry = moved.history[-1]
        self.assertEqual(
            (entry.source, entry.to, entry.at, entry.commit), ("build", "gate", NOW + 10, COMMIT)
        )

    def test_ended_request_never_moves_again(self) -> None:
        for stage in ("main", "cancelled"):
            with self.assertRaisesRegex(StateError, "already ended"):
                move(request_in(stage), "queue")

    def test_return_and_cancellation_need_a_reason(self) -> None:
        for source, to in (("gate", "rework"), ("queue", "cancelled")):
            with self.assertRaisesRegex(StateError, "needs a reason"):
                move(request_in(source), to)

    def test_third_return_calls_a_person_whose_decision_restarts_the_count(self) -> None:
        request = request_in("gate")
        for count in (1, 2):
            request = move(request, "rework", reason="tests fail")
            self.assertEqual((request.stage, request.reworks), ("rework", count))
            request = move(move(request, "build"), "gate")
            self.assertEqual(request.round, count + 1)
        request = move(request, "rework", reason="tests fail")
        self.assertEqual(request.stage, "escalated")
        self.assertIn("without passing: tests fail", request.reason)
        self.assertEqual(move(request, "build").reworks, 0)

    def test_running_execution_holds_every_move_except_escalation(self) -> None:
        request = request_in("gate", executions={"checker": Execution("checker", handle="h")})
        with self.assertRaisesRegex(StateError, "still running"):
            move(request, "rework", reason="x", alive=frozenset({"h"}))
        self.assertEqual(move(request, "escalated", alive=frozenset({"h"})).stage, "escalated")

    def test_blocked_request_does_not_leave_the_queue_but_can_be_cancelled(self) -> None:
        with self.assertRaisesRegex(StateError, "waits for other"):
            move(request_in("queue"), "build", blocker="waits for other")
        self.assertEqual(move(request_in("queue"), "cancelled", reason="x", blocker="y").stage, "cancelled")

    def test_new_commit_stops_a_checked_request_from_advancing(self) -> None:
        with self.assertRaisesRegex(StateError, "new commit"):
            move(request_in("batch"), "tests", commit_changed=True)

    def test_stage_names_come_from_configuration(self) -> None:
        settings = parse_settings(
            {
                "roles": {
                    "initial": "todo",
                    "verification": "check",
                    "rework": "fix",
                    "escalation": "help",
                    "done": "shipped",
                    "cancelled": "dropped",
                },
                "stages": {
                    "todo": {"next": ["check", "dropped"], "before_delivery": True},
                    "check": {"next": ["fix"], "runs_agents": True},
                    "fix": {"next": ["todo"]},
                    "help": {"next": ["todo"], "waits_for_person": True},
                    "shipped": {},
                    "dropped": {},
                },
            }
        )
        request = Request("one", "check", MERGED)
        self.assertEqual(follow_git(settings, request, Facts(NOW)).stage, "shipped")

    def test_blocked_request_may_still_be_escalated(self) -> None:
        moved = move(request_in("queue"), "escalated", reason="dependency", blocker="two was cancelled")
        self.assertEqual(moved.stage, "escalated")


class EvidenceTest(unittest.TestCase):
    def test_boolean_is_not_a_round_number(self) -> None:
        self.refuse("round", verdict(round=True))

    def test_recovery_cannot_move_the_evidence_cutoff_backwards(self) -> None:
        running = Execution("checker", handle="gone")
        request = request_in("gate", executions={"checker": running})
        lost = recover(request, Facts(NOW - 20))
        restarted = start_execution(SETTINGS, lost, running, Facts(NOW - 10, frozenset({"gone"})))
        finished = finish_execution(SETTINGS, restarted, "checker", Facts(NOW + 1))
        with self.assertRaisesRegex(StateError, "older"):
            move(finished, "review", verdict(NOW - 5))

    def refuse(self, pattern: str, *evidence: Evidence, reason: str = "") -> None:
        with self.assertRaisesRegex(StateError, pattern):
            move(request_in("gate"), "review", *evidence, reason=reason)

    def test_favorable_verdict_on_the_current_work_advances(self) -> None:
        self.assertEqual(move(request_in("gate"), "review", verdict()).stage, "review")

    def test_checked_stage_does_not_advance_without_evidence(self) -> None:
        self.refuse("needs evidence")

    def test_verdict_on_another_commit_or_round_is_refused(self) -> None:
        self.refuse("about commit", verdict(commit="c" * 40))
        self.refuse("about round 2", verdict(round=2))
        self.refuse("about round None", verdict(round=None))

    def test_verdict_that_names_only_the_commit_counts_while_it_is_recent(self) -> None:
        content = json.dumps({"commit": COMMIT, "verdict": "APPROVE"})
        self.assertEqual(move(request_in("gate"), "review", Evidence("v", NOW + 1, content)).stage, "review")
        self.refuse("older than this stage", Evidence("v", NOW - 1, content))

    def test_leftover_of_an_earlier_stage_is_refused(self) -> None:
        self.refuse("older than this stage", verdict(written_at=NOW - 1))

    def test_delivery_note_only_has_to_be_recent(self) -> None:
        note = Evidence("delivery.md", NOW + 1, "# done")
        self.assertEqual(move(request_in("build"), "gate", note).stage, "gate")
        with self.assertRaisesRegex(StateError, "older"):
            move(request_in("build"), "gate", replace(note, written_at=NOW - 1))

    def test_unfavorable_unclear_or_truncated_verdict_is_refused(self) -> None:
        self.refuse("did not pass", verdict(passed=False))
        self.refuse("did not pass", verdict(passed=None))
        self.refuse("does not allow", verdict(verdict="DOUBT"))
        self.refuse("does not allow", verdict(verdict="CHANGES"), reason="minor")
        self.refuse("cut short", Evidence("v", NOW + 1, '{"commit":'))
        unclear = {"commit": COMMIT, "round": 1}
        self.refuse("neither", Evidence("v", NOW + 1, json.dumps(unclear)))

    def test_one_bad_verdict_among_good_ones_is_enough_to_refuse(self) -> None:
        self.refuse("does not allow", verdict(), verdict(verdict="DOUBT"))

    def test_configured_verdict_passes_only_with_a_reason(self) -> None:
        settings = replace(SETTINGS, accepted_with_reason=("MINOR",))
        evidence = (verdict(verdict="MINOR"),)
        with self.assertRaisesRegex(StateError, "give a reason"):
            transition(settings, request_in("gate"), Order("review", "", evidence), Facts(NOW + 2))
        moved = transition(
            settings, request_in("gate"), Order("review", "only names", evidence), Facts(NOW + 2)
        )
        self.assertEqual(moved.reason, "only names")

    def test_file_that_contradicts_itself_is_refused(self) -> None:
        self.refuse("does not allow", verdict(passed=True, verdict="CHANGES"))
        self.refuse("did not pass", verdict(passed=False, verdict="APPROVE"))

    def test_batch_verdict_covers_each_listed_request(self) -> None:
        batch = Evidence("batch.json", NOW + 1, json.dumps({"passed": True, "commits": {"one": COMMIT}}))
        self.assertEqual(move(request_in("tests"), "evidence", batch).stage, "evidence")
        other = replace(batch, text=json.dumps({"passed": True, "commits": {"two": COMMIT}}))
        with self.assertRaisesRegex(StateError, "about commit None"):
            move(request_in("tests"), "evidence", other)

    def test_execution_that_did_not_finish_voids_the_verdict(self) -> None:
        lost = Execution("checker", ExecutionStatus.LOST)
        with self.assertRaisesRegex(StateError, "did not finish"):
            move(request_in("gate", executions={"checker": lost}), "review", verdict())


class FollowGitTest(unittest.TestCase):
    def follow(self, request: Request, commit_changed: bool = False) -> str:
        return follow_git(SETTINGS, request, Facts(NOW, commit_changed=commit_changed)).stage

    def test_merged_request_is_closed_from_any_stage(self) -> None:
        for stage in ("queue", "gate", "batch", "approval", "escalated"):
            self.assertEqual(self.follow(request_in(stage, branch=MERGED)), "main")

    def test_new_commit_voids_the_check_only_after_the_check(self) -> None:
        for stage, expected in (
            ("build", "build"),
            ("gate", "gate"),
            ("review", "gate"),
            ("approval", "gate"),
        ):
            self.assertEqual(self.follow(request_in(stage), commit_changed=True), expected)

    def test_partly_merged_work_stays_open_while_being_built_or_fixed(self) -> None:
        builder = {"builder": Execution("builder", handle="h")}
        self.assertEqual(self.follow(request_in("build", branch=MERGED, executions=builder)), "build")
        self.assertEqual(self.follow(request_in("rework", branch=MERGED)), "rework")
        self.assertEqual(self.follow(request_in("queue", branch=MERGED, round=2)), "queue")

    def test_what_was_merged_before_a_return_does_not_prove_the_next_round(self) -> None:
        returned = enter(SETTINGS, request_in("gate", branch=MERGED), Order("rework", "x"), NOW)
        self.assertEqual((returned.branch.merged, returned.branch.start_commit), (False, COMMIT))

    def test_done_is_refused_without_proof_and_says_why(self) -> None:
        with self.assertRaisesRegex(StateError, "1 commit\\(s\\) missing"):
            move(request_in("approval"), "main")


class ExecutionTest(unittest.TestCase):
    def start(self, request: Request, handle: str, *alive: str) -> Request:
        return start_execution(
            SETTINGS, request, Execution("checker", handle=handle), Facts(NOW, frozenset(alive))
        )

    def test_role_has_one_live_execution(self) -> None:
        request = self.start(request_in("gate"), "h1", "h1")
        with self.assertRaisesRegex(StateError, "still running"):
            self.start(request, "h2", "h1", "h2")
        self.assertEqual(self.start(request, "h2", "h2").executions["checker"].handle, "h2")

    def test_nothing_starts_in_a_waiting_stage_or_without_a_living_worker(self) -> None:
        with self.assertRaisesRegex(StateError, "nothing runs"):
            self.start(request_in("approval"), "h1", "h1")
        with self.assertRaisesRegex(StateError, "not running"):
            self.start(request_in("gate"), "h1")

    def test_living_or_unregistered_execution_cannot_finish(self) -> None:
        request = self.start(request_in("gate"), "h1", "h1")
        with self.assertRaisesRegex(StateError, "still running"):
            finish_execution(SETTINGS, request, "checker", Facts(NOW, frozenset({"h1"})))
        with self.assertRaisesRegex(StateError, "no open execution"):
            finish_execution(SETTINGS, request_in("gate"), "checker", Facts(NOW))

    def test_machine_failure_waits_longer_each_time_then_calls_a_person_without_a_rework(self) -> None:
        request = request_in("gate")
        for delay in (60, 120):
            request = fail(request)
            self.assertEqual((request.stage, request.reworks), ("gate", 0))
            self.assertEqual(request.executions["checker"].retry_after, NOW + delay)
        request = fail(request)
        self.assertEqual((request.stage, request.reworks), ("escalated", 0))
        self.assertIn("quota", request.reason)

    def test_retry_delay_has_a_ceiling(self) -> None:
        settings = parse_settings({"max_infrastructure_failures": 99, "retry_delay_max_s": 100})
        request = request_in("gate")
        for _ in range(9):
            request = fail_execution(settings, request, Failure("checker"), Facts(NOW))
        self.assertEqual(request.executions["checker"].retry_after, NOW + 100)

    def test_failure_count_survives_a_restart_and_a_clean_end_clears_it(self) -> None:
        request = self.start(fail(request_in("gate")), "h1", "h1")
        self.assertEqual(request.executions["checker"].infrastructure_failures, 1)
        finished = finish_execution(SETTINGS, request, "checker", Facts(NOW)).executions["checker"]
        self.assertEqual((finished.infrastructure_failures, finished.status), (0, "finished"))

    def test_recovery_turns_what_was_on_disk_into_a_draft(self) -> None:
        request = recover(self.start(request_in("gate"), "h1", "h1"), Facts(NOW + 5))
        self.assertEqual(request.executions["checker"].status, ExecutionStatus.LOST)
        self.assertEqual((request.reworks, request.executions["checker"].infrastructure_failures), (0, 0))
        again = self.start(request, "h2", "h2")
        done = finish_execution(SETTINGS, again, "checker", Facts(NOW + 6))
        with self.assertRaisesRegex(StateError, "last recovery"):
            move(done, "review", verdict(written_at=NOW + 5))
        self.assertEqual(move(done, "review", verdict(written_at=NOW + 6)).stage, "review")

    def test_recovery_leaves_living_executions_alone(self) -> None:
        request = self.start(request_in("gate"), "h1", "h1")
        self.assertIs(recover(request, Facts(NOW, frozenset({"h1"}))), request)

    def test_reused_process_number_is_not_the_same_process(self) -> None:
        handle = process_handle(os.getpid())
        self.assertTrue(is_process_alive(handle))
        self.assertFalse(is_process_alive(f"{os.getpid()}:1"))

    def test_ended_process_that_nobody_collected_counts_as_dead(self) -> None:
        with subprocess.Popen([sys.executable, "-c", ""]) as process:
            if sys.platform == "win32":
                process.wait(5)
            else:
                os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
            with self.assertRaisesRegex(StateError, "not running"):
                process_handle(process.pid)


class QueueTest(unittest.TestCase):
    def situation(self, request: Request, *others: Request, **facts: object) -> Situation:
        requests = {item.id: item for item in (request, *others)}
        items = list_queue(SETTINGS, requests, Dependencies(requests), Facts(NOW, **facts))
        return next(item.situation for item in items if item.id == request.id)

    def test_dependency_holds_until_it_is_merged_and_breaks_when_cancelled_or_absent(self) -> None:
        waiting = request_in("queue", id="two", depends_on=("one",))
        self.assertEqual(self.situation(waiting), Situation.BROKEN_DEPENDENCY)
        for stage, expected in (
            ("approval", Situation.BLOCKED),
            ("main", Situation.READY),
            ("cancelled", Situation.BROKEN_DEPENDENCY),
        ):
            self.assertEqual(self.situation(waiting, request_in(stage)), expected)

    def test_broken_dependency_is_reported_before_one_that_only_waits(self) -> None:
        waiting = request_in("queue", id="two", depends_on=("one", "absent"))
        blocker = find_blocker(SETTINGS, waiting, Dependencies({"one": request_in("build")}))
        self.assertEqual(blocker.reason, "absent does not exist")

    def test_unreadable_dependency_blocks_instead_of_breaking(self) -> None:
        waiting = request_in("queue", id="two", depends_on=("one",))
        blocker = find_blocker(SETTINGS, waiting, Dependencies({}, frozenset({"one"})))
        self.assertEqual(blocker.situation, Situation.BLOCKED)

    def test_failed_request_is_offered_again_only_after_the_delay(self) -> None:
        request = fail(request_in("gate"))
        self.assertEqual(self.situation(request), Situation.RETRY_LATER)
        self.assertEqual(self.situation(fail(request_in("gate"), NOW - 61)), Situation.READY)

    def test_running_and_human_stages_say_so(self) -> None:
        running = request_in("gate", executions={"checker": Execution("checker", handle="h")})
        self.assertEqual(self.situation(running, alive=frozenset({"h"})), Situation.RUNNING)
        self.assertEqual(self.situation(request_in("approval")), Situation.WAITING_FOR_PERSON)

    def test_free_slots_go_to_the_oldest_whatever_the_input_order(self) -> None:
        settings = parse_settings({"max_parallel": 3})
        requests = [request_in("queue", id=f"r{age}", since=NOW - age) for age in range(6)]
        requests.append(
            request_in("gate", id="busy", executions={"checker": Execution("checker", handle="h")})
        )
        results = set()
        for seed in range(5):
            random.Random(seed).shuffle(requests)
            by_id = {request.id: request for request in requests}
            items = list_queue(settings, by_id, Dependencies(by_id), Facts(NOW, frozenset({"h"})))
            results.add(tuple(items))
        self.assertEqual(len(results), 1)
        ready = [item.id for item in results.pop() if item.situation == Situation.READY]
        self.assertEqual(ready, ["r5", "r4"])


class SettingsTest(unittest.TestCase):
    def test_a_limit_that_is_not_a_number_is_refused(self) -> None:
        self.refuse("max_parallel", {"max_parallel": float("nan")})

    def test_automatic_roles_cannot_enter_done_without_git(self) -> None:
        roles = {
            "initial": "queue",
            "verification": "gate",
            "rework": "rework",
            "escalation": "escalated",
            "done": "main",
            "cancelled": "cancelled",
        }
        for automatic in ("verification", "escalation"):
            with self.subTest(automatic=automatic), self.assertRaises(ConfigError):
                parse_settings({"roles": {**roles, automatic: "main"}})

    def refuse(self, pattern: str, overrides: object) -> None:
        with self.assertRaisesRegex(ConfigError, pattern):
            parse_settings(overrides)

    def stages(self, **changes: object) -> dict[str, object]:
        names = {name: {"next": list(stage.next)} for name, stage in SETTINGS.stages.items()}
        return {"stages": {**names, **changes}}

    def test_user_file_overrides_the_defaults_and_may_be_absent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.yaml"
            self.assertEqual(load_settings(path), SETTINGS)
            path.write_text("max_reworks: 5\n")
            self.assertEqual(load_settings(path).max_reworks, 5)

    def test_flow_cannot_reach_done_without_proof(self) -> None:
        self.refuse("only proof from Git", self.stages(approval={"next": ["main", "batch"]}))

    def test_contradictory_stages_are_refused(self) -> None:
        self.refuse("nowhere is not a stage", self.stages(build={"next": ["nowhere"]}))
        self.refuse("nothing leads to island", self.stages(island={"next": ["queue"]}))
        self.refuse("have no next stage", self.stages(build={}))
        self.refuse("not in next", self.stages(build={"next": ["gate"], "verdict_for": ["batch"]}))

    def test_wrong_values_are_refused(self) -> None:
        self.refuse("unknown key max_rework", {"max_rework": 1})
        self.refuse("must be a number", {"max_parallel": "many"})
        self.refuse("must contain {id}", {"branch_template": "work"})
        self.refuse("true or false", self.stages(build={"next": ["gate"], "runs_agents": "yes"}))
        self.refuse("must be a mapping", ["a list"])


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = RequestStore(self.root)

    def test_record_survives_the_round_trip(self) -> None:
        executions = {"checker": Execution("checker", ExecutionStatus.FAILED, session="s")}
        request = move(request_in("build", depends_on=("two",)), "gate")
        request = replace(request, executions=executions)
        self.assertEqual(from_record(json.loads(json.dumps(to_record(request)))), request)

    def test_null_record_is_reported_instead_of_disappearing(self) -> None:
        self.store.create(request_in("queue"))
        (self.root / "open/one.json").write_text("null")
        _, problems = self.store.load_open()
        self.assertEqual([item.id for item in problems], ["one"])

    def test_stale_writer_is_told_to_read_again(self) -> None:
        seen = request_in("queue")
        self.store.create(seen)
        self.assertTrue(self.store.replace(seen, replace(seen, title="first"), closed=False))
        self.assertFalse(self.store.replace(seen, replace(seen, title="second"), closed=False))
        self.assertEqual(RequestStore(self.root).load("one").title, "first")

    def test_closed_request_leaves_the_open_list_but_can_still_be_read(self) -> None:
        seen = request_in("approval")
        self.store.create(seen)
        self.store.replace(seen, replace(seen, stage="main"), closed=True)
        self.assertEqual(self.store.load_open(), ({}, []))
        self.assertEqual(self.store.load("one").stage, "main")
        with self.assertRaisesRegex(StateError, "already exists"):
            self.store.create(seen)

    def test_corrupt_record_is_reported_and_the_others_still_load(self) -> None:
        self.store.create(request_in("queue"))
        (self.root / "open" / "bad.json").write_text('{"id": "ba')
        (self.root / "open" / "odd.json").write_text('{"id": "odd"}')
        requests, problems = self.store.load_open()
        self.assertEqual((list(requests), [item.id for item in problems]), (["one"], ["bad", "odd"]))

    def test_request_cannot_wait_for_itself(self) -> None:
        with self.assertRaisesRegex(StateError, "circular"):
            self.store.create(request_in("queue", depends_on=("one",)))
        self.store.create(request_in("queue", id="two", depends_on=("three",)))
        self.store.create(request_in("queue", id="three", depends_on=("one",)))
        with self.assertRaisesRegex(StateError, "circular"):
            self.store.create(request_in("queue", depends_on=("two",)))

    def test_id_cannot_leave_the_directory(self) -> None:
        for request_id in ("../out", "", ".hidden", "a/b"):
            with self.assertRaisesRegex(StateError, "invalid id"):
                self.store.load(request_id)


class RepositoryTestCase(unittest.TestCase):
    """A temporary repository with one commit on `main`, isolated from the user's Git configuration."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.clone = self.root / "web-shop"
        self.clone.mkdir()
        environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        environment |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        environment["ASTRONOUS_HOME"] = str(self.root / "home")
        for person in ("AUTHOR", "COMMITTER"):
            environment |= {f"GIT_{person}_NAME": "Test", f"GIT_{person}_EMAIL": "test@example.com"}
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "main")
        self.commit("main", "root.txt")

    def git(self, *arguments: str) -> str:
        command = ["git", "-C", str(self.clone), *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def objects(self) -> list[str]:
        """Count the objects; sizes are left out because some file systems report blocks that move with nothing written."""
        return [line for line in self.git("count-objects", "-v").splitlines() if not line.startswith("size")]

    def commit(self, branch: str, name: str, text: str = "x") -> str:
        if self.git("branch", "--show-current") != branch:
            self.git("checkout", "-q", branch)
        (self.clone / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def merge(self, branch: str, into: str = "main") -> None:
        self.git("checkout", "-q", into)
        self.git("merge", "-q", "--no-ff", "-m", f"merge {branch}", branch)

    def branch(self, name: str) -> str:
        self.git("branch", name, "main")
        return name


class ProofTest(RepositoryTestCase):
    def test_force_replaced_work_cannot_prove_a_base_only_merge(self) -> None:
        start = self.git("rev-parse", "main")
        discarded = self.commit(self.branch("one"), "old.txt")
        self.commit("main", "other.txt")
        self.git("branch", "-f", "one", start)
        self.merge("main", into="one")
        self.assertFalse(self.prove("one", start_commit=start, work_commit=discarded)[0])

    def test_a_branch_that_only_merged_the_base_has_no_work(self) -> None:
        start = self.git("rev-parse", "main")
        self.branch("one")
        self.commit("main", "other.txt")
        self.merge("main", into="one")
        self.assertFalse(self.prove("one", start_commit=start)[0])

    def prove(self, branch: str, **known: str) -> tuple[bool, str]:
        commit = self.git("rev-parse", branch)
        proof = Repository(self.clone).prove("main", Branch(branch, commit, **known))
        return proof.merged, proof.reason

    def test_commit_outside_the_base_is_counted_and_merging_it_is_the_proof(self) -> None:
        self.commit(self.branch("one"), "one.txt")
        self.assertEqual(self.prove("one"), (False, "1 commit(s) missing from main"))
        self.merge("one")
        self.assertTrue(self.prove("one")[0])

    def test_branch_without_work_is_an_ancestor_but_not_merged(self) -> None:
        start = self.git("rev-parse", "main")
        self.branch("one")
        self.assertIn("since the round started", self.prove("one", start_commit=start)[1])
        self.commit("main", "other.txt")
        self.git("branch", "-f", "one", "main")
        merged, reason = self.prove("one", start_commit=start)
        self.assertFalse(merged)
        self.assertIn("itself", reason)

    def test_fast_forwarded_work_counts_when_it_was_seen_before(self) -> None:
        commit = self.commit(self.branch("one"), "one.txt")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--ff-only", "one")
        self.assertFalse(self.prove("one")[0])
        self.assertTrue(self.prove("one", work_commit=commit)[0])

    def test_leftover_merge_counts_only_when_it_brings_nothing(self) -> None:
        self.commit(self.branch("one"), "one.txt")
        self.merge("one")
        self.commit("main", "later.txt")
        self.merge("main", into="one")
        self.assertIn("only empty merges", self.prove("one")[1])
        (self.clone / "smuggled.txt").write_text("x")
        self.git("add", ".")
        self.git("commit", "-q", "--amend", "--no-edit")
        self.commit("main", "more.txt")
        before = self.objects()
        self.assertEqual(self.prove("one"), (False, "a merge commit has content missing from main"))
        self.assertEqual(self.objects(), before, "the trial merge wrote to the repository")


class TrackerTest(RepositoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = NOW
        self.alive: set[str] = set()
        self.settings = parse_settings(
            {"repository": str(self.clone), "base_ref": "main", "branch_template": "{id}"}
        )
        self.store = RequestStore(self.root / "requests")
        self.tracker = self.new_tracker()

    def new_tracker(self) -> Tracker:
        return Tracker(self.settings, self.store, lambda: self.now, self.alive.__contains__)

    def create(self, name: str, **fields: object) -> Request:
        return self.tracker.create(NewRequest(name, branch=self.branch(name), **fields))

    def stage(self, name: str) -> str:
        return self.store.load(name).stage

    def to_review(self, name: str) -> None:
        for stage in ("build", "gate"):
            self.tracker.move(name, Order(stage))
        commit = self.git("rev-parse", name)
        self.tracker.move(name, Order("review", evidence=(verdict(commit=commit),)))

    def test_reconcile_finishes_a_close_that_was_interrupted(self) -> None:
        self.create("one")
        rename = Path.replace

        def interrupt(path: Path, target: Path) -> Path:
            if target.parent.name == "closed":
                raise KeyboardInterrupt
            return rename(path, target)

        with mock.patch.object(Path, "replace", interrupt), self.assertRaises(KeyboardInterrupt):
            self.tracker.move("one", Order("cancelled", "withdrawn"))
        self.store = RequestStore(self.root / "requests")
        self.assertEqual(self.new_tracker().reconcile(), ([], []))
        self.assertEqual(self.stage("one"), "cancelled")
        self.assertEqual(self.store.load_open(), ({}, []))

    def test_late_merge_of_returned_commit_does_not_close_the_fix(self) -> None:
        self.create("one")
        self.commit("one", "one.txt")
        self.to_review("one")
        self.tracker.move("one", Order("rework", "fix the result"))
        self.tracker.move("one", Order("build"))
        self.merge("one")
        self.tracker.move("one", Order("gate"))
        self.assertEqual(self.tracker.reconcile(), ([], []))
        self.assertEqual(self.stage("one"), "gate")
        self.commit("one", "one.txt", "fixed")
        self.merge("one")
        self.tracker.reconcile()
        self.assertEqual(self.stage("one"), "main")

    def test_stale_reconciler_cannot_close_newer_delivery(self) -> None:
        self.create("one")
        self.commit("one", "one.txt")
        self.tracker.move("one", Order("build"))
        self.merge("one")
        writer = Tracker(self.settings, RequestStore(self.root / "requests"), lambda: NOW, lambda _: False)
        original = Repository.tips

        def after_snapshot(repository: Repository, base: str, branch: str = "") -> dict[str, Tip]:
            tips = original(repository, base, branch)
            if not branch:
                self.commit("one", "one.txt", "still outside")
                writer.move("one", Order("gate"))
            return tips

        with mock.patch.object(Repository, "tips", after_snapshot):
            self.tracker.reconcile()
        current = self.store.load("one")
        self.assertEqual((current.stage, current.branch.commit), ("gate", self.git("rev-parse", "one")))

    def test_concurrent_recovery_returns_a_session_once(self) -> None:
        self.create("one")
        self.tracker.move("one", Order("build"))
        self.alive.add("h")
        self.tracker.start("one", Execution("builder", handle="h", session="s"))
        self.alive.clear()
        other = Tracker(self.settings, RequestStore(self.root / "requests"), lambda: NOW, lambda _: False)
        save = self.store.replace

        def race(seen: Request, changed: Request, *, closed: bool) -> bool:
            self.assertEqual(len(other.recover()[0]), 1)
            return save(seen, changed, closed=closed)

        with mock.patch.object(self.store, "replace", race):
            self.assertEqual(self.tracker.recover(), ([], []))

    def test_reconcile_closes_a_request_only_after_the_real_merge(self) -> None:
        self.create("one")
        self.commit("one", "one.txt")
        self.assertEqual(self.tracker.reconcile(), ([], []))
        with self.assertRaisesRegex(StateError, "not merged"):
            self.tracker.move("one", Order("main"))
        self.merge("one")
        changes, problems = self.tracker.reconcile()
        self.assertEqual(([item.to for item in changes], problems), (["main"], []))
        self.assertEqual(self.store.load_open()[0], {})

    def test_branch_deleted_after_the_merge_still_closes(self) -> None:
        self.create("one")
        self.commit("one", "one.txt")
        self.tracker.reconcile()
        self.merge("one")
        self.git("branch", "-D", "one")
        self.tracker.reconcile()
        self.assertEqual(self.stage("one"), "main")

    def test_branch_that_does_not_exist_yet_waits(self) -> None:
        self.tracker.create(NewRequest("one"))
        self.assertEqual(self.tracker.reconcile(), ([], []))
        with self.assertRaisesRegex(StateError, "no commit known"):
            self.tracker.move("one", Order("main"))

    def test_commit_after_the_check_sends_the_request_back_to_it(self) -> None:
        self.create("one")
        self.commit("one", "one.txt")
        self.to_review("one")
        new = self.commit("one", "one.txt", "y")
        with self.assertRaisesRegex(StateError, "new commit"):
            self.tracker.move("one", Order("batch", evidence=(verdict(commit=new),)))
        self.tracker.reconcile()
        request = self.store.load("one")
        self.assertEqual((request.stage, request.branch.commit), ("gate", new))

    def test_merged_request_closes_once_its_builder_finishes(self) -> None:
        self.create("one")
        self.tracker.move("one", Order("build"))
        self.alive.add("h")
        self.tracker.start("one", Execution("builder", handle="h"))
        self.commit("one", "one.txt")
        self.merge("one")
        self.tracker.reconcile()
        self.assertEqual(self.stage("one"), "build")
        self.alive.clear()
        self.tracker.finish("one", "builder")
        self.tracker.reconcile()
        self.assertEqual(self.stage("one"), "main")

    def test_fix_asked_after_a_partial_merge_must_be_merged_too(self) -> None:
        self.create("one")
        self.commit("one", "one.txt")
        self.tracker.move("one", Order("build"))
        self.tracker.move("one", Order("gate"))
        self.merge("one")
        for order in (Order("rework", "wrong"), Order("build"), Order("gate")):
            self.tracker.move("one", order)
        self.tracker.reconcile()
        self.assertEqual(self.stage("one"), "gate")
        self.commit("one", "one.txt", "fixed")
        self.merge("one")
        self.tracker.reconcile()
        self.assertEqual(self.stage("one"), "main")

    def test_quiet_cycle_costs_two_git_commands_and_no_write(self) -> None:
        for name in ("one", "two", "three"):
            self.create(name)
            self.commit(name, f"{name}.txt")
        self.tracker.reconcile()
        with (
            mock.patch.object(Repository, "_start", autospec=True, side_effect=Repository._start) as calls,
            mock.patch.object(RequestStore, "replace") as writes,
        ):
            self.tracker.reconcile()
        self.assertEqual([call.args[1] for call in calls.call_args_list], ["rev-parse", "for-each-ref"])
        writes.assert_not_called()

    def test_broken_repository_is_reported_and_changes_nothing(self) -> None:
        self.create("one")
        self.tracker.create(NewRequest("two", branch="one"))
        before = self.store.load("one")
        self.settings = replace(self.settings, repository=str(self.root / "gone"))
        changes, problems = self.new_tracker().reconcile()
        self.assertEqual((changes, [item.id for item in problems]), ([], ["one", "two"]))
        self.assertEqual(self.store.load("one"), before)

    def test_recovery_returns_the_session_to_reopen_once(self) -> None:
        self.create("one")
        self.tracker.move("one", Order("build"))
        self.alive.add("h")
        self.tracker.start("one", Execution("builder", handle="h", session="s1", worktree="w1"))
        self.assertEqual(self.tracker.recover(), ([], []))
        self.alive.clear()
        lost, _ = self.tracker.recover()
        self.assertEqual(
            [(item.role, item.session, item.worktree) for item in lost], [("builder", "s1", "w1")]
        )
        self.assertEqual(self.tracker.recover(), ([], []))

    def test_dependent_request_is_released_by_the_merge(self) -> None:
        self.create("one")
        self.create("two", depends_on=("one",))
        with self.assertRaisesRegex(StateError, "waits for one"):
            self.tracker.move("two", Order("build"))
        self.commit("one", "one.txt")
        self.merge("one")
        items, _ = self.tracker.queue()
        self.assertEqual([(item.id, item.situation) for item in items], [("two", Situation.READY)])

    def test_concurrent_writers_lose_no_update(self) -> None:
        self.create("one")
        self.tracker.move("one", Order("build"))
        self.settings = replace(self.settings, max_infrastructure_failures=1000)

        def fail_often() -> None:
            tracker = Tracker(
                self.settings, RequestStore(self.root / "requests"), lambda: NOW, lambda _handle: False
            )
            for _ in range(10):
                tracker.fail("one", Failure("builder"))

        with ThreadPoolExecutor(4) as writers:
            for writer in [writers.submit(fail_often) for _ in range(4)]:
                writer.result()
        self.assertEqual(self.store.load("one").executions["builder"].infrastructure_failures, 40)


class CommandLineTest(RepositoryTestCase):
    def run_cli(self, *arguments: str) -> tuple[int, dict]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(arguments)
        return code, json.loads(output.getvalue())

    def setUp(self) -> None:
        super().setUp()
        config = self.root / "home" / "config" / "state.yaml"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"repository": str(self.clone), "base_ref": "main"}))

    def test_request_goes_from_creation_to_the_base(self) -> None:
        self.assertEqual(self.run_cli("create", "one")[0], 0)
        self.assertEqual(self.run_cli("move", "one", "build")[0], 0)
        self.assertEqual(self.run_cli("start", "one", "builder", str(os.getpid()))[0], 0)
        self.assertEqual(self.run_cli("queue")[1]["items"][0]["situation"], "running")
        commit = self.commit(self.branch("work/one"), "one.txt")
        self.assertEqual(self.run_cli("finish", "one", "builder")[0], 1)
        with mock.patch.object(cli, "is_process_alive", return_value=False):
            self.assertEqual(self.run_cli("finish", "one", "builder")[0], 0)
        self.assertEqual(self.run_cli("move", "one", "gate")[0], 0)
        report = self.root / "verdict.json"
        report.write_text(json.dumps({"commit": commit, "round": 1, "passed": True}))
        self.assertEqual(self.run_cli("move", "one", "batch", "--evidence", str(report))[0], 0)
        self.merge("work/one")
        self.assertEqual(self.run_cli("reconcile")[1]["items"][0]["to"], "main")
        self.assertEqual(self.run_cli("show", "one")[1]["request"]["stage"], "main")

    def test_refusal_exits_with_one_and_a_message(self) -> None:
        self.run_cli("create", "one")
        code, answer = self.run_cli("move", "one", "batch")
        self.assertEqual((code, answer["ok"]), (1, False))
        self.assertIn("not allowed", answer["error"])
        self.assertEqual(self.run_cli("move", "one", "build", "--evidence", "/none")[0], 1)

    def test_branches_without_a_request_can_be_checked(self) -> None:
        self.commit(self.branch("one"), "one.txt")
        self.merge("one")
        self.branch("two")
        _, answer = self.run_cli("check-merged", "one", "two", "absent")
        self.assertEqual([item["merged"] for item in answer["items"]], [True, False, False])


if __name__ == "__main__":
    unittest.main()

"""Behavior of the merge train: pure planning and search, then whole batches on temporary repositories."""

import contextlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError, StateError
from astronous.quality.merge_train import Candidate, CommandRunner, MergeTrain, RunRequest, RunResult, cli
from astronous.quality.merge_train.bisection import Span, choose_cuts, narrow, whole_stack
from astronous.quality.merge_train.candidates import read_candidates
from astronous.quality.merge_train.errors import InfrastructureError, MergeTrainError
from astronous.quality.merge_train.git import Repository
from astronous.quality.merge_train.model import (
    Batch,
    BatchState,
    Branch,
    Ejection,
    EjectionKind,
    LedgerEntry,
    Track,
)
from astronous.quality.merge_train.planner import Facts, Plan, Policy, Waiting, plan_batches
from astronous.quality.merge_train.runner import Scope, Status
from astronous.quality.merge_train.settings import parse_settings
from astronous.quality.merge_train.train import ExitCode
from astronous.quality.merge_train.unions import NotAdditiveError, join_additions, repeated_declarations
from tests.unit.programs_world import ends_soon

IDENTITY = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "tester@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "tester@example.com",
}
REGISTRY = "# start\n\nregister(old)\n\n# end\n"
Files = Mapping[str, str | None]
"""New content per file; None deletes it."""
POLICY = Policy({Track.STANDARD: 3, Track.ISOLATED: 2}, ("low", "medium"), ("build",))


def commit_of(name: str) -> str:
    return name.encode().hex().ljust(40, "0")[:40]


def candidate(name: str, since: float = 0, risk: str = "low", **fields: Any) -> Candidate:
    return Candidate(name, commit_of(name), risk, ready_since=since, **fields)


def plan(candidates: Sequence[Candidate], **facts: Any) -> Plan:
    known = {"live": (), "ledger": {}, "base": "base", "merged": (), "missing": (), "stacked": {}}
    return plan_batches(Facts(tuple(candidates), **{**known, **facts}), POLICY)


def shape(result: Plan) -> list[tuple[str, list[str]]]:
    return [(str(batch.track), [item.id for item in batch.candidates]) for batch in result.batches]


class PlannerTest(unittest.TestCase):
    def test_planning_does_not_rescan_live_branches_for_each_new_batch(self) -> None:
        live = tuple(
            Batch(
                n,
                Track.STANDARD,
                n,
                BatchState.TESTING,
                "base",
                branches=(Branch(f"old{n}", commit_of(str(n))),),
            )
            for n in range(1, 1001)
        )
        queued = [candidate(f"next{n}") for n in range(10000)]
        reads = 0
        original = Batch.all_branches

        def counted(batch: Batch) -> tuple[Branch, ...]:
            nonlocal reads
            reads += 1
            self.assertLessEqual(reads, 5 * len(live), "rescanning live batches")
            return original.__get__(batch)

        with mock.patch.object(Batch, "all_branches", property(counted)):
            self.assertEqual(len(plan(queued, live=live).batches), 3334)

    def test_risky_branches_and_their_dependents_travel_apart(self) -> None:
        risky = candidate("risky", 3, "high")
        child = candidate("child", 1, depends_on=("risky",))
        build = candidate("tooling", 5, "medium", areas=("build",))
        result = plan([candidate("a", 2), child, risky, candidate("b", 4), build])
        self.assertEqual(
            shape(result),
            [("standard", ["a", "b"]), ("isolated", ["risky", "child"]), ("isolated", ["tooling"])],
        )

    def test_unknown_risk_is_treated_as_risky(self) -> None:
        self.assertEqual(shape(plan([candidate("a", risk="")])), [("isolated", ["a"])])

    def test_same_facts_in_any_order_give_the_same_plan(self) -> None:
        items = [candidate(f"c{n}", n % 3, depends_on=(f"c{n - 4}",) if n > 8 else ()) for n in range(14)]
        expected = plan(items)
        for seed in range(5):
            shuffled = random.Random(seed).sample(items, len(items))
            self.assertEqual(plan(shuffled), expected)

    def test_a_full_batch_opens_another(self) -> None:
        result = plan([candidate(name, since) for since, name in enumerate("abcde")])
        self.assertEqual(shape(result), [("standard", ["a", "b", "c"]), ("standard", ["d", "e"])])

    def test_branch_waits_for_a_dependency_outside_the_target(self) -> None:
        child = candidate("child", depends_on=("parent",))
        parent = candidate("parent", ready=False)
        self.assertIn("depends on parent", plan([child, parent]).waiting[0].reason)
        self.assertEqual(shape(plan([child, parent], merged={parent.commit})), [("standard", ["child"])])

    def test_circular_dependencies_wait_instead_of_looping(self) -> None:
        result = plan([candidate("a", depends_on=("b",)), candidate("b", depends_on=("a",))])
        self.assertEqual((shape(result), len(result.waiting)), ([], 2))

    def test_urgent_branch_opens_the_next_batch(self) -> None:
        items = [candidate(name, since) for since, name in enumerate("abc")]
        result = plan([*items, candidate("urgent", 9, "high", urgent=True)])
        self.assertEqual(shape(result)[0], ("isolated", ["urgent"]))
        result = plan([*items, candidate("urgent", 9, urgent=True)])
        self.assertEqual(shape(result)[0], ("standard", ["urgent", "a", "b"]))

    def test_urgent_branch_goes_before_an_idle_track(self) -> None:
        live = Batch(1, Track.STANDARD, 1, BatchState.TESTING, "base")
        result = plan([candidate("risky", 1, "high"), candidate("urgent", 9, urgent=True)], live=(live,))
        self.assertEqual(shape(result)[0], ("standard", ["urgent"]))

    def test_new_commit_of_a_travelling_branch_waits_for_its_batch(self) -> None:
        live = Batch(
            4, Track.STANDARD, 1, BatchState.READY, "base", branches=(Branch("a", commit_of("old")),)
        )
        self.assertEqual(plan([candidate("a")], live=(live,)).waiting, (Waiting("a", "in batch 4"),))

    def test_attempt_on_another_base_does_not_hold_the_same_branches(self) -> None:
        branches = (Branch("a", commit_of("a")),)
        for base, expected in (("base", []), ("older", [("standard", ["a"])])):
            live = Batch(1, Track.STANDARD, 1, BatchState.BASE_BROKEN, base, branches=branches)
            with self.subTest(base=base):
                self.assertEqual(shape(plan([candidate("a")], live=(live,))), expected)

    def test_conflict_with_a_landed_branch_stands_until_a_new_commit(self) -> None:
        rival = ("rival", commit_of("rival"))
        clash = Ejection("a", commit_of("a"), EjectionKind.CONFLICT, "clash", against=(rival,))
        ledger = {"a": LedgerEntry(ejection=clash), "rival": LedgerEntry(landed_commit=rival[1])}
        self.assertEqual(shape(plan([candidate("a")], ledger=ledger)), [])
        del ledger["rival"]
        self.assertEqual(shape(plan([candidate("a")], ledger=ledger)), [("standard", ["a"])])

    def test_track_without_a_batch_in_progress_goes_first(self) -> None:
        live = Batch(1, Track.STANDARD, 1, BatchState.TESTING, "base")
        result = plan([candidate("a", 1), candidate("risky", 2, "high")], live=(live,))
        self.assertEqual([track for track, _ in shape(result)], ["isolated", "standard"])

    def test_branch_not_ready_or_not_fetched_stays_out(self) -> None:
        absent = candidate("absent")
        result = plan([absent, candidate("draft", ready=False)], missing={absent.commit})
        self.assertEqual([item.id for item in result.waiting], ["absent"])
        self.assertEqual(shape(result), [])


class SearchTest(unittest.TestCase):
    def test_finds_every_first_failure_with_any_number_of_lanes(self) -> None:
        for size in range(1, 9):
            for culprit in range(size + 1):
                for width in (1, 2, 3):
                    span = whole_stack(size)
                    while not span.is_narrowed:
                        cuts = choose_cuts(span, width)
                        self.assertTrue(cuts and len(cuts) <= width)
                        span = narrow(span, {cut: cut >= culprit for cut in cuts})
                    self.assertEqual(span, Span(culprit - 1, culprit))

    def test_a_later_position_that_passes_does_not_hide_the_first_failure(self) -> None:
        self.assertEqual(narrow(whole_stack(8), {2: True, 5: False}), Span(-1, 2))

    def test_two_lanes_need_fewer_rounds_than_one(self) -> None:
        self.assertEqual(choose_cuts(whole_stack(8), 2), (2, 5))


class UnionTest(unittest.TestCase):
    def conflict(self, ours: str, base: str, theirs: str) -> str:
        return f"top\n<<<<<<< a\n{ours}||||||| b\n{base}=======\n{theirs}>>>>>>> c\nTitle\n=======\n"

    def test_additions_of_both_sides_are_kept_and_a_shared_start_enters_once(self) -> None:
        text = self.conflict("new\nx\n", "", "new\ny\n")
        self.assertEqual(join_additions(text), "top\nnew\nx\ny\nTitle\n=======\n")

    def test_changed_lines_and_ambiguous_markers_are_refused(self) -> None:
        for text in (
            self.conflict("x\n", "old\n", "y\n"),
            self.conflict("x\n", "", "Title\n=======\n"),
            "<<<<<<< a\nx\n",
            "one side of a file Git cannot merge\n",
        ):
            with self.subTest(text=text), self.assertRaises(NotAdditiveError):
                join_additions(text)

    def test_repetition_counts_only_when_the_merge_created_it(self) -> None:
        self.assertEqual(repeated_declarations(["f( a", "f(a"], ["f(a"], ["f(a"]), ("f(a",))
        self.assertEqual(repeated_declarations(["f(a", "f(a"], ["f(a", "f(a"], ["f(a"]), ())


class ConfigurationTest(unittest.TestCase):
    def test_bad_options_are_refused_by_name(self) -> None:
        for options, name in (
            ({}, "repository"),
            ({"repository": "shop", "lanes": 2}, "lanes"),
            ({"repository": "shop", "max_lanes": 0}, "max_lanes"),
            ({"repository": "shop", "runner": "make test"}, "runner"),
            ({"repository": "shop", "target": "--force"}, "target"),
            ({"repository": "shop", "unique_declarations": [{"files": ["*"]}]}, "unique_declarations"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ConfigError, name):
                parse_settings(options, Path("state"))

    def test_candidates_need_a_frozen_commit_and_one_entry_each(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "candidates.json"
            with self.assertRaisesRegex(ConfigError, "must hold a list"):
                read_candidates(source)
            entry = {"id": "a", "commit": commit_of("a")}
            for entries, message in (
                ([{"id": "a", "commit": "work/a"}], "full hash"),
                ([entry, entry], "more than once"),
                ([{**entry, "depends_on": "b"}], "list of texts"),
            ):
                source.write_text(json.dumps(entries))
                with self.subTest(message=message), self.assertRaisesRegex(ConfigError, message):
                    read_candidates(source)


class RunnerTest(unittest.TestCase):
    def run_script(self, script: str, timeout_s: float = 20) -> RunResult:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        runner = CommandRunner([sys.executable, "-c", script], timeout_s, Path(directory.name))
        return runner(RunRequest(1, 2, "lane", "base", "commit", Scope.TESTS, ("t1",)))

    def test_answer_comes_from_the_last_line(self) -> None:
        script = (
            "import json, sys; request = json.load(sys.stdin); print('noise');"
            "print(json.dumps({'status': 'tests_failed', 'failures': request['tests']}))"
        )
        self.assertEqual(self.run_script(script), RunResult(Status.TESTS_FAILED, ("t1",)))

    def test_anything_but_an_answer_is_a_machine_failure(self) -> None:
        for script in ("raise SystemExit(7)", "print('garbage')", 'print(\'{"status": "green"}\')'):
            with self.subTest(script=script):
                self.assertIs(self.run_script(script).status, Status.INFRASTRUCTURE_ERROR)

    def test_timeout_stops_the_command(self) -> None:
        self.assertIn("stopped after", self.run_script("import time; time.sleep(30)", 0.2).detail)

    def test_timeout_also_stops_what_the_command_started(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            note = Path(directory, "child")
            script = (
                "import subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"open({str(note)!r}, 'w').write(str(child.pid)); time.sleep(60)"
            )
            self.assertIn("stopped after", self.run_script(script, 2).detail)
            self.assertTrue(ends_soon(int(note.read_text())))


class Workshop:
    """A server, a clone and a runner that fails test T while any file holds a line `BROKEN:T`."""

    template: Path

    def __init__(self, root: Path) -> None:
        shutil.copytree(self.template, root, dirs_exist_ok=True)
        self.root = root
        self.git("remote", "add", "origin", str(root / "server.git"))
        self.candidates: list[Candidate] = []
        self.requests: list[RunRequest] = []
        self.machine_failures = 0
        self.flaky: dict[str, int] = {}
        self.mutex = threading.Lock()
        self.options: dict[str, Any] = {"repository": str(root / "clone"), "runner": ["unused"]}

    @classmethod
    def build_template(cls, root: Path) -> None:
        cls.template = root
        for arguments in (["--bare", "server.git"], ["clone"]):
            subprocess.run(["git", "init", "-q", "-b", "main", *arguments], cwd=root, check=True)
        workshop = cls.__new__(cls)
        workshop.root = root
        workshop.commit({"base.txt": "base\n", "names.registry": REGISTRY}, "start")
        workshop.git("push", "-q", "../server.git", "main")

    def git(self, *arguments: str, where: str = "clone") -> str:
        command = ["git", "-C", str(self.root / where), *arguments]
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files: Files, message: str) -> str:
        for name, text in files.items():
            path = self.root / "clone" / name
            path.unlink() if text is None else path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def move_target(self, files: Files) -> str:
        commit = self.commit(files, "direct")
        self.git("push", "-q", "origin", "main")
        return commit

    def target(self) -> str:
        return self.git("rev-parse", "main", where="server.git")

    def deliver(self, name: str, files: Files | None = None, start: str = "main", **fields: Any) -> Candidate:
        self.git("checkout", "-q", "-B", f"work/{name}", start)
        commit = self.commit(files or {f"{name}.txt": "fine\n"}, name)
        self.git("checkout", "-q", "main")
        values = {"risk": "low", "ready_since": float(len(self.candidates)), **fields}
        self.candidates = [item for item in self.candidates if item.id != name]
        self.candidates.append(Candidate(name, commit, **values))
        return self.candidates[-1]

    def train(self, **options: Any) -> MergeTrain:
        settings = parse_settings({**self.options, **options}, self.root / "state")
        return MergeTrain(settings, self.root / "state", lambda: self.candidates, self.run, lambda: 0.0)

    def run(self, request: RunRequest) -> RunResult:
        worktree = Path(request.worktree)
        head = self.git("rev-parse", "HEAD", where=str(worktree))
        assert head == request.commit, "the lane is not at the requested commit"
        with self.mutex:
            self.requests.append(request)
            if self.machine_failures:
                self.machine_failures -= 1
                return RunResult(Status.INFRASTRUCTURE_ERROR, detail="machine-a is off")
        text = "".join(path.read_text() for path in sorted(worktree.iterdir()) if path.name != ".git")
        if "BROKEN:build" in text or ("calls old()" in text and "new signature" in text):
            return RunResult(Status.BUILD_FAILED, ("error",), ("/build/names.registry",))
        asked = request.tests if request.scope is Scope.TESTS else ("t1", "t2", "t3")
        failures = [test for test in asked if f"BROKEN:{test}\n" in text]
        with self.mutex:
            for test in (test for test in asked if self.flaky.get(test)):
                self.flaky[test] -= 1
                failures.append(test)
        return RunResult(Status.TESTS_FAILED if failures else Status.PASSED, tuple(failures))


def names(batch: Batch | None) -> list[str]:
    assert batch is not None
    return [item.id for item in batch.branches]


def ejected(batch: Batch | None) -> dict[str, str]:
    assert batch is not None
    return {item.id: str(item.kind) for item in batch.ejections}


class TrainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        patch = mock.patch.dict(os.environ, IDENTITY)
        patch.start()
        cls.addClassCleanup(patch.stop)
        template = tempfile.TemporaryDirectory()
        cls.addClassCleanup(template.cleanup)
        Workshop.build_template(Path(template.name))

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.shop = Workshop(Path(directory.name))

    def planned(self, **options: Any) -> list[str]:
        batches = self.shop.train(**options).plan().batches
        return [item.id for item in batches[0].candidates] if batches else []

    def test_lane_symlink_cannot_clean_another_worktree(self) -> None:
        shop = self.shop
        shop.deliver("a")
        other = shop.root / "other"
        shop.git("worktree", "add", "-q", "--detach", str(other))
        (other / "draft").write_text("unfinished")
        lane = shop.root / "state/worktrees/merge-train-lane-1"
        lane.parent.mkdir(parents=True)
        lane.symlink_to(other, target_is_directory=True)
        outcome = shop.train().assemble()
        self.assertTrue((other / "draft").is_file())
        self.assertEqual(outcome.code, ExitCode.MACHINE_FAILED)

    def test_approval_cannot_restore_a_rewound_target(self) -> None:
        shop, train = self.shop, self.shop.train()
        original = shop.target()
        shop.move_target({"temporary": "withdrawn later"})
        shop.deliver("a")
        train.assemble()
        push = Repository.push_target

        def rewind(repository: Repository, *commits: str) -> str:
            shop.git("update-ref", "refs/heads/main", original, where="server.git")
            return push(repository, *commits)

        with mock.patch.object(Repository, "push_target", rewind):
            outcome = train.approve(1, "owner")
        self.assertEqual((outcome.code, shop.target()), (ExitCode.REFUSED, original))

    def test_approval_does_not_report_a_removed_batch_as_already_present(self) -> None:
        shop, train = self.shop, self.shop.train()
        before = shop.target()
        shop.deliver("a")
        train.assemble()
        self.assertEqual(train.approve(1, "owner").code, ExitCode.DONE)
        shop.git("update-ref", "refs/heads/main", before, where="server.git")
        self.assertEqual(train.approve(1, "owner").code, ExitCode.REFUSED)
        self.assertEqual(shop.target(), before)

    def test_live_listing_does_not_scan_the_archive(self) -> None:
        store = self.shop.train()._store
        store.save(Batch(1, Track.STANDARD, 1, BatchState.TESTING, "base"))
        with mock.patch.object(store, "_numbers", wraps=store._numbers) as scans:
            self.assertEqual([batch.number for batch in store.live()], [1])
        self.assertNotIn(mock.call("closed"), scans.call_args_list)

    def test_restack_checks_dependencies_removed_from_the_target(self) -> None:
        shop, train = self.shop, self.shop.train()
        original = shop.target()
        shop.deliver("parent")
        train.assemble()
        train.approve(1, "owner")
        shop.candidates.clear()
        shop.deliver("child", depends_on=("parent",))
        shop.deliver("other")
        self.assertEqual(names(train.assemble().batch), ["child", "other"])
        shop.git("update-ref", "refs/heads/main", original, where="server.git")
        restacked = train.assemble().batch
        self.assertEqual((names(restacked), ejected(restacked)), (["other"], {"child": "dependency"}))

    def test_withdrawal_also_removes_carriers_of_the_commit(self) -> None:
        shop, train = self.shop, self.shop.train()
        parent = shop.deliver("parent")
        shop.deliver("carrier", start="work/parent")
        shop.deliver("other")
        train.assemble()
        shop.candidates.remove(parent)
        self.assertEqual(train.approve(1, "owner").code, ExitCode.REFUSED)
        self.assertEqual(names(train.assemble().batch), ["other"])
        self.assertEqual(self.planned(), [])

    def test_contained_delivery_still_needs_approval_if_withdrawn(self) -> None:
        shop, train = self.shop, self.shop.train()
        parent = shop.deliver("parent", ready_since=4)
        shop.deliver("carrier", start="work/parent")
        shop.deliver("other")
        self.assertEqual(ejected(train.assemble().batch), {"parent": "contained"})
        shop.candidates.remove(parent)
        before = shop.target()
        outcome = train.approve(1, "owner")
        self.assertEqual((outcome.code, shop.target()), (ExitCode.REFUSED, before))
        self.assertEqual(names(train.assemble().batch), ["other"])

    def test_carrier_is_free_again_when_the_same_commit_is_delivered_again(self) -> None:
        shop, train = self.shop, self.shop.train()
        parent = shop.deliver("parent")
        shop.deliver("carrier", start="work/parent")
        train.assemble()
        shop.candidates.remove(parent)
        self.assertEqual(train.approve(1, "owner").code, ExitCode.REFUSED)
        self.assertEqual(train.assemble().code, ExitCode.REFUSED)
        self.assertEqual(self.planned(), [])
        shop.candidates.append(parent)
        self.assertEqual(self.planned(), ["parent", "carrier"])

    def test_rejection_after_a_landing_that_was_interrupted_respects_git(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        head = train.assemble().batch.head
        with (
            mock.patch.object(train._yard, "close", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            train.approve(1, "owner")
        self.assertEqual(shop.target(), head)
        outcome = shop.train().reject(1, "too late")
        self.assertEqual((outcome.code, train.get(1).state), (ExitCode.REFUSED, BatchState.LANDED))

    def test_interrupted_close_stops_protecting_the_stack_later(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        train.assemble()
        with (
            mock.patch.object(Repository, "release", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            train.reject(1, "withdrawn")
        shop.train().assemble()
        self.assertEqual(train.get(1).state, BatchState.REJECTED)
        self.assertEqual(shop.git("for-each-ref", "refs/merge-train/batch-1"), "")

    def test_retired_hold_cannot_be_resumed_as_an_invisible_batch(self) -> None:
        shop = self.shop
        shop.move_target({"broken": "BROKEN:t1\n"})
        shop.deliver("a")
        self.assertEqual(shop.train().assemble().batch.state, BatchState.BASE_BROKEN)
        shop.move_target({"broken": "fixed"})
        runs = len(shop.requests)
        outcome = shop.train().resume(1)
        self.assertEqual((outcome.code, len(shop.requests)), (ExitCode.REFUSED, runs))

    def test_a_different_failure_on_confirmation_proves_no_culprit(self) -> None:
        shop = self.shop
        shop.deliver("a")
        failure = RunResult(Status.TESTS_FAILED, ("t1",))
        answers = [failure, failure, RunResult(Status.PASSED), RunResult(Status.BUILD_FAILED)]
        with mock.patch.object(shop, "run", side_effect=answers):
            batch = shop.train(retries=1, max_unstable_rounds=1).assemble().batch
        assert batch is not None
        self.assertEqual((batch.state, ejected(batch)), (BatchState.FAILED, {}))

    def test_intermediate_build_break_cannot_prove_the_head_test_failure(self) -> None:
        shop = self.shop
        shop.deliver("api", {"api": "new signature"})
        shop.deliver("caller", {"use": "calls old()"})
        shop.deliver("fix", {"use": "calls new()"}, start="work/caller")
        shop.deliver("bad", {"bad": "BROKEN:t1\n"})
        batch = shop.train(max_lanes=1, retries=1, max_unstable_rounds=1).assemble().batch
        assert batch is not None
        self.assertEqual((batch.state, ejected(batch)), (BatchState.FAILED, {}))

    def test_a_base_that_does_not_build_is_blamed_even_when_a_branch_repairs_it(self) -> None:
        shop = self.shop
        shop.move_target({"module": "BROKEN:build"})
        shop.deliver("repair", {"module": "works"})
        shop.deliver("bad", {"bad": "BROKEN:t1\n"})
        batch = shop.train(max_lanes=1).assemble().batch
        self.assertEqual((batch.state, ejected(batch)), (BatchState.BASE_BROKEN, {}))

    def test_whitespace_line_replacement_is_not_an_addition(self) -> None:
        shop = self.shop
        shop.move_target({"layout": "start\n    \nend\n"})
        for name in ("a", "b"):
            shop.deliver(name, {"layout": f"start\n{name}\nend\n"})
        batch = shop.train(union_files=["layout"]).assemble().batch
        self.assertEqual(ejected(batch), {"b": "conflict"})

    def test_next_batch_is_tested_while_the_first_awaits_approval(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        self.assertEqual(train.assemble().code, ExitCode.DONE)
        self.assertEqual(train.assemble().code, ExitCode.WAITING_FOR_APPROVAL)
        self.assertEqual(len(shop.requests), 1)
        shop.deliver("b")
        second = train.assemble().batch
        assert second is not None
        self.assertEqual((second.lane, second.parent, names(second)), (2, 1, ["b"]))
        shop.deliver("c")
        self.assertEqual(train.assemble().message, "no free lane")
        self.assertIn("approve batch 1 first", train.approve(2, "owner").message)
        self.assertEqual(train.approve(1, "owner").code, ExitCode.DONE)
        self.assertEqual(train.approve(2, "owner").code, ExitCode.DONE)
        self.assertEqual((shop.target(), len(shop.requests)), (second.head, 2))

    def test_two_processes_work_on_different_batches(self) -> None:
        self.shop.deliver("a")
        self.shop.deliver("risky", risk="high")
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda train: train.assemble(), [self.shop.train(), self.shop.train()]))
        self.assertEqual(sorted(names(item.batch) for item in outcomes), [["a"], ["risky"]])
        self.assertEqual({item.batch.lane for item in outcomes if item.batch}, {1, 2})

    def test_every_culprit_leaves_and_the_rest_is_tested_whole(self) -> None:
        shop = self.shop
        for name, text in {"f1": "ok", "f2": "BROKEN:t1", "f3": "ok", "f4": "BROKEN:t2", "f5": "ok"}.items():
            shop.deliver(name, {f"{name}.txt": f"{text}\n"})
        shop.deliver("f6", depends_on=("f4",))
        batch = shop.train(max_lanes=3).assemble().batch
        assert batch is not None
        self.assertEqual(names(batch), ["f1", "f3", "f5"])
        self.assertEqual(ejected(batch), {"f2": "broken", "f4": "broken", "f6": "dependency"})
        last = shop.requests[-1]
        self.assertEqual((last.scope, last.commit, batch.tested_commit), (Scope.FULL, batch.head, batch.head))
        self.assertGreater(len({request.lane for request in shop.requests}), 1)
        self.assertEqual(self.planned(), [])
        shop.deliver("f2")
        self.assertEqual(self.planned(), ["f2"])

    def test_branch_that_breaks_only_in_combination_is_found(self) -> None:
        self.shop.deliver("new", {"api.txt": "new signature\n"})
        self.shop.deliver("other")
        self.shop.deliver("caller", {"use.txt": "calls old()\n"})
        batch = self.shop.train().assemble().batch
        assert batch is not None
        self.assertEqual((names(batch), ejected(batch)), (["new", "other"], {"caller": "broken"}))
        self.assertIn("on top of new, other", batch.ejections[0].reason)

    def test_broken_base_blames_nobody_and_is_not_tried_again_until_it_moves(self) -> None:
        shop = self.shop
        shop.move_target({"bad.txt": "BROKEN:t1\n"})
        shop.deliver("a", start="main~1")
        outcome = shop.train().assemble()
        assert outcome.batch is not None
        self.assertEqual((outcome.code, outcome.batch.state), (ExitCode.REFUSED, "base_broken"))
        self.assertEqual((outcome.batch.failures, ejected(outcome.batch)), (("t1",), {}))
        runs = len(shop.requests)
        self.assertEqual(shop.train().assemble().code, ExitCode.DONE)
        self.assertIn("resume 1", shop.train().plan().waiting[0].reason)
        self.assertEqual(len(shop.requests), runs)
        self.assertEqual(shop.train(known_failures=["t1"]).resume(1).code, ExitCode.DONE)
        shop.train().reject(1, "start over")
        shop.deliver("a", {"a.txt": "again\n"}, start="main~1")
        shop.train().assemble()
        shop.move_target({"bad.txt": "repaired\n"})
        batch = shop.train().assemble().batch
        assert batch is not None
        self.assertEqual((batch.state, batch.base), ("ready", shop.target()))

    def test_flaky_test_is_recorded_and_blames_nobody(self) -> None:
        self.shop.deliver("a")
        self.shop.flaky["t3"] = 1
        batch = self.shop.train().assemble().batch
        assert batch is not None
        self.assertEqual(([item.test for item in batch.flaky], ejected(batch)), (["t3"], {}))
        self.assertEqual(self.shop.requests[-1].tests, ("t3",))

    def test_failure_that_vanishes_during_isolation_holds_the_batch(self) -> None:
        self.shop.deliver("a")
        answers = [RunResult(Status.TESTS_FAILED, ("t1",))] * 4 + [RunResult(Status.PASSED)] * 2
        with mock.patch.object(self.shop, "run", side_effect=answers * 2):
            outcome = self.shop.train(max_lanes=1, max_unstable_rounds=2).assemble()
        assert outcome.batch is not None
        self.assertEqual((outcome.batch.state, ejected(outcome.batch)), ("failed", {}))
        self.assertIn("without a culprit", self.shop.train().plan().waiting[0].reason)

    def test_run_limit_holds_the_batch_with_suspects_and_resume_starts_over(self) -> None:
        for name, text in {"g1": "ok", "g2": "BROKEN:t1", "g3": "ok", "g4": "ok"}.items():
            self.shop.deliver(name, {f"{name}.txt": f"{text}\n"})
        outcome = self.shop.train(max_runs=5, max_lanes=1).assemble()
        assert outcome.batch is not None
        self.assertEqual((outcome.code, outcome.batch.state), (ExitCode.REFUSED, "failed"))
        self.assertEqual((ejected(outcome.batch), len(self.shop.requests)), ({}, 5))
        self.assertEqual(outcome.batch.unisolated, ("g2", "g3", "g4"))
        self.shop.deliver("g5")
        self.assertEqual(self.planned(), ["g5"])
        resumed = self.shop.train().resume(1).batch
        assert resumed is not None
        self.assertEqual((names(resumed), ejected(resumed)), (["g1", "g3", "g4"], {"g2": "broken"}))
        self.assertEqual(resumed.runs, len(self.shop.requests) - 5)

    def test_held_branches_are_free_again_when_the_target_moves(self) -> None:
        self.shop.deliver("a", {"a.txt": "BROKEN:t1\n"})
        self.shop.train(max_runs=1).assemble()
        self.assertEqual(self.planned(), [])
        self.shop.move_target({"other.txt": "x\n"})
        self.assertEqual(ejected(self.shop.train().assemble().batch), {"a": "broken"})
        self.assertEqual(self.shop.train().get(1).state, BatchState.FAILED)

    def test_branch_that_repairs_the_base_takes_the_others_with_it(self) -> None:
        self.shop.move_target({"bad.txt": "BROKEN:t1\n"})
        self.shop.deliver("a")
        self.shop.train().assemble()
        self.shop.deliver("repair", {"bad.txt": "repaired\n"}, urgent=True)
        self.assertEqual(names(self.shop.train().assemble().batch), ["repair", "a"])
        with self.assertRaisesRegex(MergeTrainError, "a already in batch 2"):
            self.shop.train().resume(1)

    def test_machine_failure_blames_nobody_and_the_batch_resumes(self) -> None:
        self.shop.deliver("a")
        self.shop.deliver("b", {"b.txt": "BROKEN:t1\n"})
        self.shop.machine_failures = 1
        outcome = self.shop.train().assemble()
        assert outcome.batch is not None
        self.assertEqual((outcome.code, ejected(outcome.batch)), (ExitCode.MACHINE_FAILED, {}))
        self.assertIn("machine-a is off", outcome.batch.infrastructure_error)
        resumed = self.shop.train().assemble().batch
        assert resumed is not None
        self.assertEqual((resumed.number, names(resumed), ejected(resumed)), (1, ["a"], {"b": "broken"}))
        self.assertEqual(resumed.infrastructure_error, "")

    def test_conflict_leaves_with_its_dependents_and_returns_when_the_rival_is_gone(self) -> None:
        first = self.shop.deliver("a", {"base.txt": "from a\n"})
        self.shop.deliver("b", {"base.txt": "from b\n"})
        self.shop.deliver("b2", depends_on=("b",))
        self.shop.deliver("c")
        batch = self.shop.train().assemble().batch
        assert batch is not None
        self.assertEqual((names(batch), ejected(batch)), (["a", "c"], {"b": "conflict", "b2": "dependency"}))
        clash = batch.ejections[0]
        self.assertEqual((clash.files, clash.against), (("base.txt",), (("a", first.commit),)))
        self.assertIn("from b", clash.excerpt)
        self.assertEqual(self.planned(), [])
        self.shop.train().reject(1, "not wanted", ["a"])
        self.assertEqual(self.planned(), ["b", "b2", "c"])

    def test_only_listed_text_files_that_both_sides_had_are_joined(self) -> None:
        for title, ours, theirs, options in (
            ("deleted", {"base.txt": "from a\n"}, {"base.txt": None}, ["*"]),
            ("created twice", {"new.txt": "from a\n"}, {"new.txt": "from b\n"}, ["*"]),
            ("binary", {"base.txt": "a\0"}, {"base.txt": "b\0"}, ["*"]),
            ("not listed", {"base.txt": "base\na\n"}, {"base.txt": "base\nb\n"}, ["*.md"]),
        ):
            with self.subTest(title=title):
                self.setUp()
                self.shop.deliver("a", ours)
                self.shop.deliver("b", theirs)
                batch = self.shop.train(union_files=options).assemble().batch
                self.assertEqual((names(batch), ejected(batch)), (["a"], {"b": "conflict"}))

    def test_additions_in_listed_files_are_joined_but_a_repeated_name_is_refused(self) -> None:
        def registry(line: str) -> Files:
            return {"names.registry": REGISTRY.replace("# start\n", f"# start\n{line}\n")}

        for name, line in {
            "a": "register(one)",
            "b": "register(two)",
            "c": "register(one) # again",
            "d": "register(three) # BROKEN:build",
        }.items():
            self.shop.deliver(name, registry(line))
        unique = {"files": ["*.registry"], "pattern": r"register\([a-z]+"}
        options = {"union_files": ["*.registry"], "unique_declarations": [unique]}
        batch = self.shop.train(**options).assemble().batch
        assert batch is not None
        self.assertEqual((names(batch), ejected(batch)), (["a", "b"], {"c": "conflict", "d": "conflict"}))
        self.assertIn("register(one", batch.ejections[0].reason)
        self.assertIn("were kept", batch.ejections[1].reason)
        self.assertEqual([item.branch for item in batch.unions], ["b"])
        joined = self.shop.git("show", f"{batch.head}:names.registry")
        self.assertIn("register(one)\nregister(two)\n", joined)

    def test_name_repeated_by_a_clean_merge_is_refused_before_any_run(self) -> None:
        self.shop.deliver("a", {"names.registry": f"register(new)\n{REGISTRY}"})
        self.shop.deliver("b", {"names.registry": f"{REGISTRY}register(new)\n"})
        unique = {"files": ["*.registry"], "pattern": r"register\([a-z]+"}
        batch = self.shop.train(unique_declarations=[unique]).assemble().batch
        self.assertEqual((names(batch), ejected(batch)), (["a"], {"b": "conflict"}))
        self.assertEqual(len(self.shop.requests), 1)

    def test_branch_that_changes_nothing_leaves(self) -> None:
        self.shop.deliver("a", {"same.txt": "same\n"})
        self.shop.deliver("b", {"same.txt": "same\n"})
        self.assertEqual(ejected(self.shop.train().assemble().batch), {"b": "empty"})

    def test_contained_branch_comes_back_when_its_carrier_leaves(self) -> None:
        self.shop.deliver("a", ready_since=5.0)
        self.shop.deliver("b", {"b.txt": "BROKEN:t1\n"}, start="work/a", ready_since=1.0)
        self.shop.deliver("c", depends_on=("a",), ready_since=6.0)
        self.shop.deliver("d", ready_since=7.0)
        batch = self.shop.train().assemble().batch
        self.assertEqual(names(batch), ["d"])
        self.assertEqual(ejected(batch), {"a": "contained", "b": "broken", "c": "dependency"})
        self.assertEqual(names(self.shop.train().assemble().batch), ["a", "c"])

    def test_approval_needs_a_name_and_the_tested_base(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        train.assemble()
        before = shop.target()
        outcome = train.approve(1)
        self.assertEqual((outcome.code, shop.target()), (ExitCode.REFUSED, before))
        self.assertIn("dry run", outcome.message)
        moved = shop.move_target({"other.txt": "x\n"})
        self.assertIn("moved after the tests", train.approve(1, "owner").message)
        self.assertEqual(shop.target(), moved)
        batch = train.assemble().batch
        assert batch is not None
        self.assertEqual((batch.number, batch.base, batch.restacks), (1, moved, 1))
        self.assertEqual(train.approve(1, "owner").code, ExitCode.DONE)
        self.assertEqual((shop.target(), train.get(1).approved_by), (batch.head, "owner"))
        self.assertEqual(train.approve(1, "owner").message, "already in the target")

    def test_head_that_was_not_the_one_tested_is_refused(self) -> None:
        self.shop.deliver("a")
        self.shop.train().assemble()
        stored = self.shop.root / "state/live/1.json"
        stored.write_text(json.dumps({**json.loads(stored.read_text()), "tested_commit": "another"}))
        self.assertIn("do not belong to this commit", self.shop.train().approve(1, "owner").message)

    def test_target_that_moves_during_the_push_is_never_overwritten(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        train.assemble()
        moved: list[str] = []
        real = Repository.push_target

        def race(repository: Repository, *commits: str) -> str:
            moved.append(shop.move_target({"other.txt": "y\n"}))
            return real(repository, *commits)

        with mock.patch.object(Repository, "push_target", race):
            outcome = train.approve(1, "owner")
        self.assertEqual((outcome.code, shop.target()), (ExitCode.REFUSED, moved[0]))
        self.assertEqual(train.get(1).state, BatchState.READY)

    def test_crash_after_the_push_is_recognized_as_landed(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        batch = train.assemble().batch
        assert batch is not None
        shop.git("push", "-q", "origin", f"{batch.head}:refs/heads/main")
        with mock.patch.object(Repository, "push_target", side_effect=AssertionError("second push")):
            self.assertEqual(train.approve(1, "owner").code, ExitCode.DONE)
        self.assertEqual(train.get(1).state, BatchState.LANDED)
        shop.candidates = []
        shop.deliver("child", depends_on=("a",))
        self.assertEqual(self.planned(), ["child"])

    def test_branch_withdrawn_while_waiting_never_lands(self) -> None:
        shop, train = self.shop, self.shop.train()
        for name in "abc":
            shop.deliver(name)
        train.assemble()
        before = shop.target()
        shop.deliver("b", {"b.txt": "second delivery\n"})
        outcome = train.approve(1, "owner")
        self.assertEqual((outcome.code, shop.target()), (ExitCode.REFUSED, before))
        self.assertEqual(ejected(outcome.batch), {"b": "withdrawn"})
        batch = train.assemble().batch
        self.assertEqual((names(batch), shop.requests[-1].scope), (["a", "c"], Scope.FULL))
        self.assertEqual(train.approve(1, "owner").code, ExitCode.DONE)

    def test_rejected_parent_sends_the_next_batch_back_to_the_target(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        train.assemble()
        shop.deliver("b")
        train.assemble()
        self.assertEqual(train.reject(1, "not wanted").code, ExitCode.DONE)
        self.assertEqual(train.approve(2, "owner").code, ExitCode.REFUSED)
        batch = train.assemble().batch
        assert batch is not None
        self.assertEqual((batch.number, batch.parent, batch.base), (2, None, shop.target()))
        self.assertNotIn("a.txt", shop.git("ls-tree", "--name-only", batch.head))
        self.assertIn("rejected", train.plan().waiting[0].reason)

    def test_reject_waits_for_the_lane_and_names_unknown_branches(self) -> None:
        train = self.shop.train()
        self.shop.deliver("a")
        train.assemble()
        self.assertIn("not in batch 1: z", train.reject(1, "typo", ["z"]).message)
        with train._store.lane_lock(1):
            self.assertIn("is working", train.reject(1, "now").message)
        with self.assertRaisesRegex(MergeTrainError, "no batch 9"):
            train.reject(9, "absent")

    def test_dirty_lane_left_by_a_crash_changes_nothing(self) -> None:
        self.shop.deliver("a")
        self.shop.deliver("b", {"base.txt": "from b\n"})
        self.shop.machine_failures = 1
        self.shop.train().assemble()
        lane = self.shop.root / "state/worktrees/merge-train-lane-1"
        (lane / "base.txt").write_text("half done\n")
        (lane / "stray.txt").write_text("BROKEN:t1\n")
        Path(self.shop.git("rev-parse", "--git-path", "index.lock", where=str(lane))).touch()
        outcome = self.shop.train().assemble()
        self.assertEqual((outcome.code, outcome.message), (ExitCode.DONE, "ready for approval"))
        self.assertEqual((names(outcome.batch), ejected(outcome.batch)), (["a", "b"], {}))

    def test_deleted_lane_is_created_again_without_forgetting_other_worktrees(self) -> None:
        self.shop.deliver("a")
        self.shop.machine_failures = 1
        self.shop.train().assemble()
        self.shop.git("worktree", "add", "-q", "--detach", "../elsewhere")
        (self.shop.root / "elsewhere").rename(self.shop.root / "unmounted")
        shutil.rmtree(self.shop.root / "state/worktrees/merge-train-lane-1")
        self.assertEqual(self.shop.train().assemble().code, ExitCode.DONE)
        self.assertIn("elsewhere", self.shop.git("worktree", "list"))

    def test_directory_that_is_not_our_worktree_is_never_cleaned(self) -> None:
        self.shop.deliver("a")
        lane = self.shop.root / "state/worktrees/merge-train-lane-1"
        lane.mkdir(parents=True)
        (lane / "precious.txt").write_text("mine\n")
        outcome = self.shop.train().assemble()
        self.assertEqual(outcome.code, ExitCode.MACHINE_FAILED)
        self.assertIn("not a worktree", outcome.message)
        self.assertTrue((lane / "precious.txt").exists())

    def test_clash_beyond_file_content_is_reported_as_such(self) -> None:
        tips = [self.shop.git("rev-parse", "main")]
        for pointer, parent in (("1", 0), ("2", 1), ("3", 1)):
            self.shop.git("update-index", "--add", "--cacheinfo", f"160000,{pointer * 40},library")
            tree = self.shop.git("write-tree")
            tips.append(self.shop.git("commit-tree", tree, "-p", tips[parent], "-m", pointer))
        repository = Repository(self.shop.root / "clone", "origin", "main")
        self.assertTrue(repository.try_merge(tips[2], tips[3]).has_other_conflicts)
        self.assertFalse(repository.try_merge(tips[1], tips[3]).has_other_conflicts)

    def test_git_failure_is_a_machine_failure(self) -> None:
        with self.assertRaises(InfrastructureError):
            Repository(self.shop.root, "origin", "main").fetch_target()

    def test_corrupt_batch_is_reported_and_not_guessed(self) -> None:
        train = self.shop.train()
        self.shop.deliver("a")
        train.assemble()
        stored = self.shop.root / "state/live/1.json"
        stored.write_text(stored.read_text().replace('"ready"', '"almost"'))
        with self.assertRaisesRegex(StateError, "batch 1"):
            train.assemble()

    def test_command_line_runs_a_batch_from_files(self) -> None:
        self.shop.deliver("a")
        home = self.shop.root / "home"
        answer = 'import sys; sys.stdin.read(); print(\'{"status": "passed"}\')'
        options = {"repository": str(self.shop.root / "clone"), "runner": [sys.executable, "-c", answer]}
        (home / "config").mkdir(parents=True)
        (home / "config/merge_train.yaml").write_text(json.dumps(options))
        (home / "merge_train").mkdir()
        entry = {"id": "a", "commit": self.shop.candidates[0].commit, "risk": "low"}
        (home / "merge_train/candidates.json").write_text(json.dumps([entry]))
        with mock.patch.dict(os.environ, {"ASTRONOUS_HOME": str(home)}):
            self.assertEqual(self.command("plan")[1]["batches"], [{"track": "standard", "branches": ["a"]}])
            code, result = self.command("assemble", "--lane", "2")
            self.assertEqual((code, result["batch"]["lane"], result["batch"]["state"]), (0, 2, "ready"))
            self.assertEqual(self.command("approve", "1")[0], 1)
            self.assertEqual(self.command("status")[1][0]["branches"], ["a"])
            self.assertEqual(self.command("approve", "1", "--by", "owner")[0], 0)
            self.assertIn("no lane 7", self.command("assemble", "--lane", "7")[1]["message"])

    def command(self, *arguments: str) -> tuple[int, Any]:
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = cli.main(arguments)
        return code, json.loads(output.getvalue())


if __name__ == "__main__":
    unittest.main()

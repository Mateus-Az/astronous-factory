"""What must not change or stop a merge train: the environment, the user's Git settings, odd names, the clock."""

import contextlib
import io
import itertools
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.common.files import write_json
from astronous.quality.merge_train import Candidate, MergeTrain, cli
from astronous.quality.merge_train.git import Repository
from astronous.quality.merge_train.model import Batch, BatchState, EjectionKind, Track
from astronous.quality.merge_train.planner import Facts, plan_batches
from astronous.quality.merge_train.settings import parse_settings
from astronous.quality.merge_train.store import Store
from astronous.quality.merge_train.train import ExitCode
from tests.unit import test_merge_train as shared
from tests.unit.programs_world import NOT_UTF8


class ShopTest(unittest.TestCase):
    setUpClass = shared.TrainTest.__dict__["setUpClass"]
    setUp = shared.TrainTest.setUp
    shop: shared.Workshop


class EnvironmentTest(ShopTest):
    def test_variables_of_a_git_hook_never_redirect_a_reset_to_another_repository(self) -> None:
        other, lane = self.shop.root / "other", self.shop.root / "lane"
        subprocess.run(["git", "clone", "-q", str(self.shop.root / "server.git"), str(other)], check=True)
        self.shop.git("checkout", "-q", "-b", "mine", where="other")
        (other / "staged.txt").write_text("not committed\n")
        self.shop.git("add", "-A", where="other")
        repository = Repository(self.shop.root / "clone", "origin", "main")
        repository.check_out(lane, self.shop.target())
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            repository.check_out(lane, self.shop.target())
        self.assertEqual(self.shop.git("branch", "--show-current", where="other"), "mine")
        self.assertEqual(self.shop.git("diff", "--cached", "--name-only", where="other"), "staged.txt")

    def test_runner_command_does_not_inherit_the_repository_of_a_hook(self) -> None:
        script = (
            "import json, os;"
            "print(json.dumps({'status': 'passed', 'detail': os.environ.get('GIT_DIR', 'clean')}))"
        )
        with mock.patch.dict(os.environ, {"GIT_DIR": "elsewhere"}):
            self.assertEqual(shared.RunnerTest.run_script(self, script).detail, "clean")  # type: ignore[arg-type]

    def test_grep_options_of_the_user_do_not_hide_a_repeated_name(self) -> None:
        unique = {"files": ["*.registry"], "pattern": r"register\([a-z]+"}
        registry = shared.REGISTRY
        self.shop.deliver("a", {"names.registry": f"register(new)\n{registry}"})
        self.shop.deliver("b", {"names.registry": f"{registry}register(new)\n"})
        for key in ("grep.lineNumber", "grep.column"):
            self.shop.git("config", key, "true")
        self.shop.git("config", "color.ui", "always")
        batch = self.shop.train(unique_declarations=[unique]).assemble().batch
        self.assertEqual((shared.names(batch), shared.ejected(batch)), (["a"], {"b": "conflict"}))


class LaneTest(ShopTest):
    def test_repository_left_inside_the_lane_by_a_test_does_not_block_it(self) -> None:
        self.shop.deliver("a")
        self.shop.machine_failures = 1
        self.shop.train().assemble()
        lane = self.shop.root / "state/worktrees/merge-train-lane-1"
        subprocess.run(["git", "init", "-q", str(lane / "fixture")], check=True)
        (lane / "fixture/file.txt").write_text("x\n")
        self.assertEqual(self.shop.train().assemble().code, ExitCode.DONE)
        self.assertFalse((lane / "fixture").exists())

    def test_hook_and_watcher_of_the_clone_never_run_in_the_lane(self) -> None:
        programs, trace = self.shop.root / "programs", self.shop.root / "ran"
        programs.mkdir()
        for name in ("post-checkout", "watch"):
            (programs / name).write_text(f"#!/bin/sh\ntouch '{trace.as_posix()}'\nexit 1\n", newline="\n")
            (programs / name).chmod(0o755)
        self.shop.deliver("a")
        self.shop.git("config", "core.hooksPath", programs.as_posix())
        self.shop.git("config", "core.fsmonitor", (programs / "watch").as_posix())
        trace.unlink(missing_ok=True)
        repository = Repository(self.shop.root / "clone", "origin", "main")
        repository.check_out(self.shop.root / "lane", "main")
        self.assertFalse(trace.exists())

    def test_submodule_moved_by_the_build_does_not_block_the_lane(self) -> None:
        self.shop.git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},library")
        self.shop.git("commit", "-q", "-m", "library")
        self.shop.git("push", "-q", "origin", "main")
        repository = Repository(self.shop.root / "clone", "origin", "main")
        lane = self.shop.root / "lane"
        repository.check_out(lane, "main")
        subprocess.run(["git", "init", "-q", str(lane / "library")], check=True)
        self.shop.git("commit", "-q", "--allow-empty", "-m", "x", where="lane/library")
        repository.check_out(lane, "main")
        self.assertTrue((lane / "library/.git").exists())

    def test_relative_places_do_not_depend_on_the_current_directory(self) -> None:
        self.shop.deliver("a")
        elsewhere = self.shop.root / "elsewhere"
        elsewhere.mkdir()
        with contextlib.chdir(elsewhere):
            settings = parse_settings({**self.shop.options, "worktrees_dir": "lanes"}, Path("state"))
            train = MergeTrain(
                settings, Path("state"), lambda: self.shop.candidates, self.shop.run, lambda: 0.0
            )
            self.assertEqual(train.assemble().code, ExitCode.DONE)
        self.assertEqual(settings.worktrees_dir, elsewhere / "state/lanes")
        self.assertEqual(self.shop.git("status", "--porcelain"), "")


@unittest.skipIf(sys.platform == "win32", "reason: Windows keeps names as text, never outside UTF-8")
class OddNameTest(ShopTest):
    def test_conflict_in_a_file_whose_name_is_not_utf8_leaves_the_batch(self) -> None:
        self.shop.move_target({NOT_UTF8: "base\n"})
        self.shop.deliver("a", {NOT_UTF8: "from a\n"})
        self.shop.deliver("b", {NOT_UTF8: "from b\n"})
        batch = self.shop.train().assemble().batch
        assert batch is not None
        self.assertEqual((shared.names(batch), shared.ejected(batch)), (["a"], {"b": "conflict"}))
        self.assertIn("from b", batch.ejections[0].excerpt)
        self.assertEqual([other for other, _ in batch.ejections[0].against], ["a"])

    def test_additions_to_a_file_whose_name_is_not_utf8_are_joined(self) -> None:
        self.shop.move_target({NOT_UTF8: "top\n\nend\n"})
        for name in "ab":
            self.shop.deliver(name, {NOT_UTF8: f"top\nfrom {name}\n\nend\n"})
        batch = self.shop.train(union_files=["*"]).assemble().batch
        self.assertEqual(shared.names(batch), ["a", "b"])


class RecordTest(ShopTest):
    def test_clock_that_goes_back_never_gives_negative_time(self) -> None:
        self.shop.deliver("a")
        train = self.shop.train()
        ticks = itertools.count(1_000.0, -10.0)
        train._tools = replace(train._tools, clock=lambda: next(ticks))
        batch = train.assemble().batch
        assert batch is not None
        self.assertTrue(all(value >= 0 for value in batch.seconds.values()), batch.seconds)

    def test_approval_of_a_commit_is_forgotten_when_the_commit_is_stacked_again(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        train.assemble()
        with mock.patch.object(Repository, "push_target", return_value="refused by the server"):
            self.assertEqual(train.approve(1, "owner").code, ExitCode.REFUSED)
        self.assertEqual(train.get(1).approved_by, "owner")
        shop.move_target({"other.txt": "x\n"})
        train.assemble()
        self.assertEqual(train.get(1).approved_by, "")

    def test_approval_is_forgotten_when_a_branch_leaves_after_it(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a")
        shop.deliver("b")
        train.assemble()
        with mock.patch.object(Repository, "push_target", return_value="refused by the server"):
            train.approve(1, "first")
        shop.candidates.pop()
        train.approve(1, "second")
        self.assertEqual(shared.names(train.assemble().batch), ["a"])
        self.assertEqual(train.get(1).approved_by, "")

    def test_contained_branch_whose_carrier_left_is_not_recorded_as_landed(self) -> None:
        shop, train = self.shop, self.shop.train()
        shop.deliver("a", ready_since=5.0)
        shop.deliver("b", {"b.txt": "BROKEN:t1\n"}, start="work/a", ready_since=1.0)
        shop.deliver("d", ready_since=7.0)
        batch = train.assemble().batch
        assert batch is not None
        self.assertEqual({item.id: item.kind for item in batch.ejections}["a"], EjectionKind.CONTAINED)
        self.assertEqual(train.approve(1, "owner").code, ExitCode.DONE)
        ledger = json.loads((shop.root / "state/ledger.json").read_text())
        self.assertEqual({name for name, entry in ledger.items() if entry["landed_commit"]}, {"d"})


class RaceTest(ShopTest):
    def test_plans_made_at_the_same_time_do_not_refuse_each_other(self) -> None:
        self.shop.deliver("a")
        for number in range(4):
            self.shop.move_target({f"{number}.txt": "x\n"})
            with ThreadPoolExecutor(4) as pool:
                plans = list(pool.map(lambda train: train.plan(), [self.shop.train() for _ in range(4)]))
            self.assertEqual({item.base for item in plans}, {self.shop.target()})

    def test_batch_is_saved_and_forgotten_while_another_lane_reads_it(self) -> None:
        store = Store(self.shop.root / "state", lambda: 0.0)
        batch = store.save(Batch(1, Track.STANDARD, 1, BatchState.READY, "base"))
        path = self.shop.root / "state/live/1.json"
        for action in (lambda: store.save(batch), lambda: store.forget_live(1)):
            with path.open() as reader:
                closing = threading.Timer(0.2, reader.close)
                closing.start()
                action()
                closing.join()
        self.assertFalse(path.exists())

    def test_file_that_is_refused_for_a_moment_is_tried_again(self) -> None:
        store = Store(self.shop.root / "state", lambda: 0.0)
        real, refusals = write_json, [PermissionError("in use"), PermissionError("in use")]

        def busy(path: Path, value: Any) -> None:
            if refusals:
                raise refusals.pop()
            real(path, value)

        with mock.patch("astronous.quality.merge_train.store.write_json", busy):
            store.save(Batch(1, Track.STANDARD, 1, BatchState.READY, "base"))
        self.assertEqual(store.get(1).number, 1)

    def test_batch_closed_by_another_process_while_it_is_looked_up_is_not_corrupt(self) -> None:
        store = Store(self.shop.root / "state", lambda: 0.0)
        batch = Batch(1, Track.STANDARD, 1, BatchState.READY, "base")
        real = Path.read_text

        def closing(path: Path, **options: Any) -> str:
            if path.parent.name == "live":
                store.close(batch, {})
                store.forget_live(batch.number)
            return real(path, **options)

        for look_up, expected in ((store.live, ()), (lambda: store.get(1).number, 1)):
            store.save(batch)
            with mock.patch.object(Path, "read_text", closing):
                self.assertEqual(look_up(), expected)
            (self.shop.root / "state/closed/1.json").unlink()


class InputTest(unittest.TestCase):
    ENTRY = {"id": "a", "commit": shared.commit_of("a")}

    def test_candidate_field_of_the_wrong_type_is_refused(self) -> None:
        for field, value in {
            "ready_since": "yesterday",
            "ready": "false",
            "urgent": 1,
            "risk": ["low"],
            "commit": int("1" * 40),
        }.items():
            with self.subTest(field=field), self.assertRaisesRegex(ConfigError, field):
                Candidate.from_dict({**self.ENTRY, field: value})

    def test_time_without_an_order_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "ready_since"):
            Candidate.from_dict({**self.ENTRY, "ready_since": float("nan")})

    def test_option_of_the_wrong_type_is_refused(self) -> None:
        for name, value in {
            "max_lanes": 1.5,
            "max_runs": float("nan"),
            "runner_timeout_s": float("inf"),
            "repository": 5,
            "worktrees_dir": 5,
            "unique_declarations": 5,
        }.items():
            with self.subTest(name=name), self.assertRaisesRegex(ConfigError, name):
                parse_settings({"repository": "shop", name: value}, Path("state"))

    def test_full_disk_is_a_machine_failure_reported_as_json(self) -> None:
        output = io.StringIO()
        with (
            mock.patch.object(cli, "_build_train", side_effect=OSError(28, "No space left on device")),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(cli.main(["plan"]), ExitCode.MACHINE_FAILED)
        self.assertIn("No space left", json.loads(output.getvalue())["message"])


class ScaleTest(unittest.TestCase):
    def test_ten_thousand_candidates_are_planned_in_a_moment(self) -> None:
        items = [
            shared.candidate(f"c{n}", n % 97, depends_on=(f"c{n - 50}",) if n % 3 == 0 and n > 50 else ())
            for n in range(10_000)
        ]
        facts = Facts(tuple(items), (), {}, "base", frozenset(), frozenset(), {})
        started = time.process_time()
        self.assertGreater(len(plan_batches(facts, shared.POLICY).batches), 1_000)
        self.assertLess(time.process_time() - started, 3)


if __name__ == "__main__":
    unittest.main()

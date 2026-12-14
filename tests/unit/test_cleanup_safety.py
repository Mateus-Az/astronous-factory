"""Ways cleanup could remove or signal what it must keep. Each one was possible once."""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from astronous.common.errors import AdapterError
from astronous.safety.cleanup import FactsStaleError, Kind, Scope, Verdict
from astronous.safety.cleanup.model import ProcessTarget
from astronous.safety.cleanup.probe import LOCAL, list_processes, make_runner
from astronous.safety.cleanup.processes import terminate
from tests.unit.test_cleanup import DAY, CleanupCase, GitCase, git


class WorktreeSafetyTest(GitCase):
    def finished(self, name: str = "web-cart") -> Path:
        path = self.add_worktree(name)
        self.commit(path, f"{name}-change")
        git(path, "push", "-q", "origin", f"work/{name}")
        self.merge_into_main(name)
        self.write_facts({name: "main"})
        return path

    def test_a_git_variable_of_the_caller_does_not_answer_for_another_repository(self) -> None:
        path = self.finished()
        (path / "notes.txt").write_text("not saved anywhere")
        variables = {"GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo)}
        with mock.patch.dict(os.environ, variables):
            self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])

    def test_a_setting_that_hides_untracked_files_does_not_hide_them_from_cleanup(self) -> None:
        path = self.finished()
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        (path / "notes.txt").write_text("not saved anywhere")
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])
        self.clean()
        self.assertTrue((path / "notes.txt").exists())

    def test_a_request_in_an_open_batch_keeps_its_worktree(self) -> None:
        self.finished()
        batch = {"merged": False, "sequence": 1, "requests": ["web-cart"]}
        self.write_facts({"web-cart": "main"}, {"b1": batch})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])

    def test_records_of_worktrees_are_pruned_only_when_worktrees_are_cleaned(self) -> None:
        path = self.finished()
        path.rename(self.root / "moved-for-a-while")
        self.clean(Scope(frozenset({Kind.PROCESS})))
        self.clean(Scope(owner="other"))
        self.assertIn("web-cart", git(self.repo, "worktree", "list"))
        self.trees.rmdir()
        self.clean()
        self.assertIn("web-cart", git(self.repo, "worktree", "list"))

    def test_one_item_over_the_volume_limit_is_kept(self) -> None:
        path = self.finished()
        self.configure(limits={"max_gb_per_run": 1e-9})
        _, execution = self.clean()
        self.assertIn("volume brake", execution.kept[0]["reason"])
        self.assertTrue(path.exists())

    def test_a_name_that_is_not_utf8_does_not_stop_the_report(self) -> None:
        self.write_facts({})
        (self.trees / os.fsdecode(b"caf\xe9")).mkdir()
        self.assertEqual(["worktree:caf\\udce9"], list(self.verdicts()))


class FactsSafetyTest(CleanupCase):
    def test_facts_from_the_future_are_stale(self) -> None:
        self.facts_age = -600
        self.write_facts({})
        with self.assertRaises(FactsStaleError):
            self.clean()


class ProcessSafetyTest(CleanupCase):
    def setUp(self) -> None:
        super().setUp()
        self.trees = self.root / "trees"
        self.trees.mkdir()
        self.configure(worktrees={"root": str(self.trees)})
        self.write_facts({"web-cart": "main", "web-menu": "build"})

    def target(self, **changes: object) -> ProcessTarget:
        values = {
            "machine": "machine-a", "pid": 500, "pgid": 500, "started_at": self.now - 3600,
            "command": "render", "folder": "/srv/jobs/job-1", "alone": False,
        }  # fmt: skip
        return ProcessTarget(**{**values, **changes})  # type: ignore[arg-type]

    def test_a_process_that_also_uses_the_worktree_of_an_open_request_is_left_alone(self) -> None:
        command = f"compare {self.trees}/web-cart {self.trees}/web-menu"
        self.machines.table[LOCAL] = [self.process(41, command=command)]
        self.assertEqual({}, self.verdicts())

    def test_a_path_that_only_ends_like_the_root_is_not_the_root(self) -> None:
        self.machines.table[LOCAL] = [self.process(41, cwd=f"/mnt/copy{self.trees}/web-cart")]
        self.assertEqual({}, self.verdicts())

    def test_only_a_group_that_the_process_leads_is_signaled_whole(self) -> None:
        cwd = str(self.trees / "web-cart")
        self.machines.table[LOCAL] = [self.process(40), self.process(41, pgid=40, cwd=cwd)]
        self.clean()
        self.assertEqual([(LOCAL, "TERM", "41")], self.machines.sent)

    def test_a_group_with_work_of_an_open_request_is_not_signaled_whole(self) -> None:
        self.machines.table[LOCAL] = [
            self.process(40, cwd=str(self.trees / "web-cart")),
            self.process(41, pgid=40, cwd=str(self.trees / "web-menu")),
        ]
        self.clean()
        self.assertEqual([(LOCAL, "TERM", "40")], self.machines.sent)

    def test_a_folder_that_climbs_out_is_never_removed(self) -> None:
        self.machines.table["machine-a"] = [self.process(500)]
        terminate(self.context(), self.target(folder="/srv/jobs/../../etc"))
        self.assertEqual([], self.machines.removed)

    def test_a_folder_where_another_process_works_is_kept(self) -> None:
        self.machines.table["machine-a"] = [
            self.process(500), self.process(600, cwd="/srv/jobs/job-1/out")
        ]  # fmt: skip
        self.assertIn("kept", terminate(self.context(), self.target()))
        self.assertEqual([], self.machines.removed)

    def test_a_machine_that_stops_answering_is_not_taken_for_an_ended_process(self) -> None:
        self.machines.table["machine-a"] = [self.process(500)]
        context = self.context()
        lists_left = [2]

        def lists_twice(table: object, machine: str) -> list[object]:
            lists_left[0] -= 1
            if lists_left[0] < 0:
                raise AdapterError("timed out")
            return [self.process(500)]

        with (
            mock.patch("astronous.safety.cleanup.probe.list_processes", lists_twice),
            self.assertRaises(AdapterError),
        ):
            terminate(context, self.target())
        self.assertEqual([], self.machines.removed)

    def test_a_process_that_survives_is_reported_and_its_folder_stays(self) -> None:
        self.machines.table["machine-a"] = [self.process(500)]
        context = self.context()
        with (
            mock.patch.object(self.machines, "_kill", lambda *arguments: ""),
            self.assertRaisesRegex(AdapterError, "still running"),
        ):
            terminate(context, self.target())
        self.assertEqual([], self.machines.removed)


class ProbeTest(CleanupCase):
    def start(self, *arguments: str, cwd: Path | None = None) -> subprocess.Popen[bytes]:
        code = "import time; print(flush=True); time.sleep(60)"
        child = subprocess.Popen(
            [sys.executable, "-c", code, *arguments], cwd=cwd or self.root, stdout=subprocess.PIPE
        )
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        assert child.stdout is not None
        self.addCleanup(child.stdout.close)
        child.stdout.readline()
        return child

    def test_arguments_cannot_forge_the_record_of_another_process(self) -> None:
        forged = "999999991|999999991|0|agent|/srv/trees/web-cart|x"
        child = self.start(*(f"a{end}{forged}" for end in ("\n", "\r", " ", "\x0b")))
        found = {item.pid: item for item in list_processes(make_runner(["{machine}"]), LOCAL)}
        self.assertNotIn(999999991, found)
        self.assertIn("web-cart", found[child.pid].command)
        self.assertLess(abs(found[child.pid].started_at - time.time()), 30)

    def test_a_folder_with_separators_or_other_bytes_is_read_as_it_is(self) -> None:
        folders = [self.root.resolve() / name for name in ("a|b", "a\nb", os.fsdecode(b"caf\xe9"))]
        for folder in folders:
            folder.mkdir()
        children = [self.start(cwd=folder) for folder in folders]
        found = {item.pid: item.cwd for item in list_processes(make_runner(["{machine}"]), LOCAL)}
        self.assertEqual([str(folder) for folder in folders], [found[child.pid] for child in children])


class CaptureSafetyTest(GitCase):
    def setUp(self) -> None:
        super().setUp()
        self.shots = self.root / "shots"
        self.configure(captures={"roots": [str(self.shots)], "keep_merged_batches": 0})

    def capture(self, owner: str) -> Path:
        path = self.shots / owner / "a.png"
        path.parent.mkdir(parents=True)
        path.write_text("pixels")
        old = self.now - 30 * DAY
        os.utime(path, (old, old))
        return path

    def test_a_link_named_after_a_finished_request_does_not_reach_another(self) -> None:
        kept = self.capture("web-menu")
        (self.shots / "b1").symlink_to(self.shots / "web-menu")
        self.write_facts({"web-menu": "build"}, {"b1": {"merged": True, "sequence": 1}})
        self.clean()
        self.assertTrue(kept.exists())

    def test_a_batch_with_the_name_of_an_open_request_does_not_free_its_captures(self) -> None:
        kept = self.capture("7")
        self.write_facts({"7": "build"}, {"7": {"merged": True, "sequence": 1}})
        self.clean()
        self.assertTrue(kept.exists())

    def test_git_is_not_asked_about_a_request_with_nothing_to_delete(self) -> None:
        names = [f"request-{number}" for number in range(20)]
        for name in names:
            (self.shots / name).mkdir(parents=True)
        self.write_facts(dict.fromkeys(names, "main"))
        with mock.patch("astronous.safety.cleanup.git.proof_in_main") as asked:
            self.assertEqual({}, self.verdicts(Scope(frozenset({Kind.CAPTURE}))))
        asked.assert_not_called()


if __name__ == "__main__":
    unittest.main()

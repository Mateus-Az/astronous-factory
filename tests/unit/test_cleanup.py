"""Behavior of cleanup: what it proves before it removes, and what it leaves alone."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from astronous.common.errors import AdapterError, ConfigError
from astronous.common.locks import lock as lock_file
from astronous.safety.cleanup import (
    BusyError,
    Context,
    FactsStaleError,
    Kind,
    Launch,
    Scope,
    Services,
    Verdict,
    build_context,
    clean_up,
    list_candidates,
    load_config,
    register_work,
)
from astronous.safety.cleanup.captures import delete
from astronous.safety.cleanup.cli import main
from astronous.safety.cleanup.execute import execute
from astronous.safety.cleanup.model import Audit, Candidate, CaptureFile, Findings
from astronous.safety.cleanup.owners import Register, RemoteWork
from astronous.safety.cleanup.probe import Process

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "agent",
    "GIT_AUTHOR_EMAIL": "agent@example.org",
    "GIT_COMMITTER_NAME": "agent",
    "GIT_COMMITTER_EMAIL": "agent@example.org",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}
DAY = 86400


def git(path: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(path), *args], env=GIT_ENV, capture_output=True, text=True, check=True
    )
    return done.stdout


class FakeMachines:
    """Machines that list a given set of processes and record every signal and removal sent to them."""

    def __init__(self) -> None:
        self.table: dict[str, list[Process]] = {}
        self.sent: list[tuple[str, str, str]] = []
        self.removed: list[tuple[str, str]] = []
        self.stubborn: set[int] = set()
        self.down: set[str] = set()
        self.kill_fails: set[str] = set()

    def __call__(self, machine: str, argv: Sequence[str]) -> str:
        if machine in self.down:
            raise AdapterError(f"{machine}: unreachable")
        if argv[0] == "bash":
            rows = self.table.get(machine, [])
            return "\n".join(
                f"{p.pid}|{p.pgid}|{int(p.started_at)}|{p.user}|{p.cwd}|{p.command}" for p in rows
            )
        if argv[0] == "kill":
            return self._kill(machine, argv[1].lstrip("-"), argv[3])
        if argv[0] == "rm":
            self.removed.append((machine, argv[3]))
        return ""

    def _kill(self, machine: str, signal: str, receiver: str) -> str:
        if receiver in self.kill_fails:
            raise AdapterError("kill: operation not permitted")
        self.sent.append((machine, signal, receiver))
        rows = self.table.get(machine, [])
        doomed = [p for p in rows if p.pgid == -int(receiver)] if receiver.startswith("-") else []
        doomed += [p for p in rows if str(p.pid) == receiver]
        if signal == "TERM":
            doomed = [p for p in doomed if p.pid not in self.stubborn]
        self.table[machine] = [p for p in rows if p not in doomed]
        return ""


class CleanupCase(unittest.TestCase):
    """A home directory, a fake set of machines, a clock and a facts file, all temporary."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / "home"
        self.now = float(int(time.time()))
        self.machines = FakeMachines()
        self.alive: dict[int, float] = {}
        self.free_bytes = 100e9
        self.sections: dict[str, dict[str, Any]] = {}
        self.facts_age = 1.0

    def configure(self, **sections: dict[str, Any]) -> None:
        self.sections = {**self.sections, **sections}

    def write_facts(self, requests: dict[str, str], batches: dict[str, Any] | None = None) -> None:
        path = self.home / "state" / "facts.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"requests": {k: {"stage": v} for k, v in requests.items()}, "batches": batches or {}})
        )
        stamp = self.now - self.facts_age * 60
        os.utime(path, (stamp, stamp))

    def services(self) -> Services:
        return Services(
            run=self.machines,
            clock=lambda: self.now,
            sleep=lambda seconds: None,
            local_start=self.alive.get,
            free_bytes=lambda path: int(self.free_bytes),
            own_pid=1,
            own_group=999_999,
            user="agent",
        )

    def context(self) -> Context:
        settings = self.home / "config" / "cleanup.yaml"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(yaml.safe_dump(self.sections))
        return build_context(load_config(self.home, settings), self.services())

    def audit(self, scope: Scope | None = None) -> Audit:
        return list_candidates(self.context(), scope or Scope())

    def verdicts(self, scope: Scope | None = None) -> dict[str, Verdict]:
        return {e.candidate.id: e.candidate.verdict for e in self.audit(scope).entries}

    def clean(self, scope: Scope | None = None, *, wide: bool = False) -> tuple[Audit, Any]:
        return clean_up(self.context(), scope or Scope(), wide=wide)

    def registered(self, **changes: Any) -> RemoteWork:
        values: dict[str, Any] = {
            "work_id": "job-1", "machine": "machine-a", "owner": "web-cart", "local_pid": 111,
            "local_started_at": 1000.0, "remote_pid": 500, "remote_started_at": self.now - 3600,
            "command_prefix": "render", "folder": "/srv/jobs/job-1", "registered_at": self.now - 3600,
            "deadline_seconds": 1800,
        }  # fmt: skip
        return RemoteWork(**{**values, **changes})

    def process(self, pid: int, **changes: Any) -> Process:
        values: dict[str, Any] = {
            "pid": pid, "pgid": pid, "started_at": self.now - 3600, "user": "agent", "cwd": "/", "command": "render --all",
        }  # fmt: skip
        return Process(**{**values, **changes})


class GitCase(CleanupCase):
    """Adds a repository with a published `main` and a directory for worktrees."""

    def setUp(self) -> None:
        super().setUp()
        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"
        self.trees = self.root / "trees"
        self.trees.mkdir()
        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], env=GIT_ENV, check=True
        )
        subprocess.run(
            ["git", "clone", "-q", str(self.origin), str(self.repo)],
            env=GIT_ENV,
            capture_output=True,
            check=True,
        )
        git(self.repo, "checkout", "-q", "-b", "main")
        self.commit(self.repo, "readme")
        git(self.repo, "push", "-q", "origin", "main")
        self.configure(git={"repository": str(self.repo)}, worktrees={"root": str(self.trees)})

    def commit(self, where: Path, name: str) -> None:
        (where / name).write_text(name)
        git(where, "add", "-A")
        git(where, "commit", "-q", "-m", name)

    def add_worktree(self, name: str) -> Path:
        git(self.repo, "worktree", "add", "-q", "-b", f"work/{name}", str(self.trees / name), "main")
        return self.trees / name

    def merge_into_main(self, name: str, *, push: bool = True) -> None:
        git(self.repo, "merge", "-q", "--no-ff", "-m", name, f"work/{name}")
        if push:
            git(self.repo, "push", "-q", "origin", "main")


class WorktreeTests(GitCase):
    def finished_worktree(self, name: str = "web-cart") -> Path:
        path = self.add_worktree(name)
        self.commit(path, f"{name}-change")
        git(path, "push", "-q", "origin", f"work/{name}")
        self.merge_into_main(name)
        self.write_facts({name: "main"})
        return path

    def test_clean_published_worktree_in_main_is_removed_with_its_proofs(self) -> None:
        path = self.finished_worktree()
        verdicts = self.verdicts()
        self.assertEqual({"worktree:web-cart": Verdict.SAFE}, verdicts)
        _, execution = self.clean()
        self.assertFalse(path.exists())
        self.assertEqual(["worktree:web-cart"], [item["id"] for item in execution.removed])
        history = (self.home / "cleanup" / "history.jsonl").read_text().splitlines()
        self.assertIn("ancestor", json.loads(history[0])["proofs"][-1])

    def test_listing_changes_nothing(self) -> None:
        path = self.finished_worktree()
        self.machines.table["machine-a"] = [self.process(500)]
        Register(self.home / "cleanup").add(self.registered(local_pid=111))
        self.audit()
        self.assertTrue(path.exists())
        self.assertEqual([], self.machines.sent)
        self.assertEqual([], self.machines.removed)

    def test_untracked_file_protects_a_finished_worktree(self) -> None:
        path = self.finished_worktree()
        (path / "notes.txt").write_text("mine")
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])
        self.clean()
        self.assertTrue((path / "notes.txt").exists())

    def test_commit_outside_main_protects_a_worktree_marked_finished(self) -> None:
        path = self.add_worktree("web-cart")
        self.commit(path, "unmerged")
        git(path, "push", "-q", "origin", "work/web-cart")
        self.write_facts({"web-cart": "main"})
        candidate = self.audit().entries[0].candidate
        self.assertEqual(Verdict.PROTECTED, candidate.verdict)
        self.assertIn("Git does not find HEAD in main", candidate.findings.blockers)

    def test_commit_not_published_protects_a_worktree_even_when_main_has_it(self) -> None:
        path = self.add_worktree("web-cart")
        self.commit(path, "local-only")
        self.merge_into_main("web-cart", push=False)
        self.configure(git={"repository": str(self.repo), "main_refs": ["main"]})
        self.write_facts({"web-cart": "main"})
        blockers = self.audit().entries[0].candidate.findings.blockers
        self.assertTrue(any("missing on origin" in blocker for blocker in blockers), blockers)
        self.assertTrue(path.exists())

    def test_squash_merged_branch_counts_as_in_main(self) -> None:
        path = self.add_worktree("web-cart")
        self.commit(path, "feature")
        git(path, "push", "-q", "origin", "work/web-cart")
        git(self.repo, "merge", "-q", "--squash", "work/web-cart")
        git(self.repo, "commit", "-q", "-m", "squashed")
        git(self.repo, "push", "-q", "origin", "main")
        self.write_facts({"web-cart": "main"})
        self.assertEqual(Verdict.SAFE, self.audit().entries[0].candidate.verdict)

    def test_reserved_names_and_the_main_repository_are_never_candidates_to_remove(self) -> None:
        self.finished_worktree("release-1")
        self.configure(worktrees={"root": str(self.trees), "protected": ["release-*"]})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:release-1"])

    def test_process_inside_a_worktree_protects_it(self) -> None:
        path = self.finished_worktree()
        self.machines.table["local"] = [self.process(7, cwd=str(path.resolve() / "build"), user="someone")]
        candidate = self.audit(Scope(frozenset({Kind.WORKTREE}))).entries[0].candidate
        self.assertEqual(Verdict.PROTECTED, candidate.verdict)
        self.assertIn("pid 7", candidate.findings.blockers[0])

    def test_open_git_operation_protects_a_worktree(self) -> None:
        path = self.finished_worktree()
        git_dir = Path(git(path, "rev-parse", "--path-format=absolute", "--git-dir").strip())
        (git_dir / "index.lock").write_text("")
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])

    def test_worktree_of_a_request_still_in_progress_is_protected(self) -> None:
        self.finished_worktree()
        self.write_facts({"web-cart": "build"})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])

    def test_worktree_without_a_known_request_is_uncertain_unless_allowed(self) -> None:
        self.finished_worktree()
        self.write_facts({"other": "main"})
        self.assertEqual(Verdict.UNCERTAIN, self.verdicts()["worktree:web-cart"])
        self.configure(worktrees={"root": str(self.trees), "remove_unowned": True})
        self.assertEqual(Verdict.SAFE, self.verdicts()["worktree:web-cart"])

    def test_link_pointing_outside_the_root_is_protected(self) -> None:
        outside = self.root / "outside"
        git(self.repo, "worktree", "add", "-q", "-b", "work/web-cart", str(outside), "main")
        (self.trees / "web-cart").symlink_to(outside)
        self.write_facts({"web-cart": "main"})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])

    def test_unreadable_facts_make_every_candidate_uncertain(self) -> None:
        self.finished_worktree()
        (self.home / "state" / "facts.json").write_text('{"requests": {"web-cart"')
        candidate = self.audit().entries[0].candidate
        self.assertEqual(Verdict.UNCERTAIN, candidate.verdict)
        self.assertIn("unreadable", candidate.findings.doubts[0])

    def test_worktree_dirtied_after_the_audit_is_skipped(self) -> None:
        path = self.finished_worktree()
        ctx = self.context()
        audit = list_candidates(ctx, Scope())
        (path / "late.txt").write_text("work in progress")
        execution = execute(ctx, audit, wide=False)
        self.assertTrue(path.exists())
        self.assertIn("changed since the audit", execution.kept[0]["reason"])

    def test_registration_of_a_deleted_worktree_is_pruned(self) -> None:
        path = self.finished_worktree()
        ctx = self.context()
        audit = list_candidates(ctx, Scope(frozenset({Kind.WORKTREE})))
        self.assertEqual(0, audit.prunable_worktrees)
        for child in sorted(path.rglob("*"), reverse=True):
            child.unlink() if not child.is_dir() else child.rmdir()
        path.rmdir()
        self.assertEqual(
            1, list_candidates(self.context(), Scope(frozenset({Kind.WORKTREE}))).prunable_worktrees
        )
        clean_up(self.context(), Scope(frozenset({Kind.WORKTREE})), wide=False)
        self.assertEqual(
            0, list_candidates(self.context(), Scope(frozenset({Kind.WORKTREE}))).prunable_worktrees
        )

    def test_owner_option_removes_only_that_requests_worktree(self) -> None:
        first, second = self.finished_worktree("web-cart"), self.finished_worktree("web-shop")
        self.write_facts({"web-cart": "main", "web-shop": "main"})
        self.clean(Scope(owner="web-cart"))
        self.assertEqual((False, True), (first.exists(), second.exists()))

    def test_volume_brake_stops_at_the_item_limit_and_wide_lifts_it(self) -> None:
        paths = [self.finished_worktree(name) for name in ("web-a", "web-b", "web-c")]
        self.write_facts({"web-a": "main", "web-b": "main", "web-c": "main"})
        self.configure(limits={"max_items_per_run": 2})
        _, execution = self.clean()
        self.assertEqual(2, len(execution.removed))
        self.assertIn("volume brake", execution.kept[0]["reason"])
        self.clean(wide=True)
        self.assertFalse(any(path.exists() for path in paths))

    def test_main_repository_inside_worktrees_root_is_protected(self) -> None:
        self.configure(git={"repository": str(self.repo)}, worktrees={"root": str(self.root)})
        self.write_facts({"repo": "main"})
        candidate = next(e.candidate for e in self.audit().entries if e.candidate.id == "worktree:repo")
        self.assertEqual(Verdict.PROTECTED, candidate.verdict)
        self.assertIn("reserved worktree", candidate.findings.blockers)

    def test_plain_directory_without_git_inside_repo_is_protected(self) -> None:
        nested = self.repo / "nested"
        plain = nested / "web-cart"
        plain.mkdir(parents=True)
        self.configure(git={"repository": str(self.repo)}, worktrees={"root": str(nested)})
        self.write_facts({"web-cart": "main"})
        candidate = self.audit().entries[0].candidate
        self.assertEqual(Verdict.PROTECTED, candidate.verdict)
        self.assertIn("has no .git", candidate.findings.blockers)

    def test_unreachable_local_processes_make_a_worktree_uncertain(self) -> None:
        path = self.finished_worktree()
        self.machines.down = {"local"}
        self.assertEqual(Verdict.UNCERTAIN, self.verdicts()["worktree:web-cart"])
        self.clean()
        self.assertTrue(path.exists())

    def test_process_entering_worktree_after_audit_stops_removal(self) -> None:
        path = self.finished_worktree()
        ctx = self.context()
        audit = list_candidates(ctx, Scope())
        self.machines.table["local"] = [self.process(7, cwd=str(path.resolve()))]
        execution = execute(ctx, audit, wide=False)
        self.assertTrue(path.exists())
        self.assertIn("changed since the audit", execution.kept[0]["reason"])


class ProcessTests(CleanupCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_facts({"web-cart": "main"})
        self.machines.table["machine-a"] = [self.process(500)]

    def register(self, **changes: Any) -> None:
        Register(self.home / "cleanup").add(self.registered(**changes))

    def test_orphan_is_ended_by_group_then_forced_and_its_folder_removed(self) -> None:
        self.register()
        self.machines.stubborn = {500}
        self.assertEqual({"process:machine-a:500": Verdict.SAFE}, self.verdicts())
        _, execution = self.clean()
        self.assertEqual([("machine-a", "TERM", "-500"), ("machine-a", "KILL", "-500")], self.machines.sent)
        self.assertEqual([("machine-a", "/srv/jobs/job-1")], self.machines.removed)
        self.assertIn("then killed", execution.removed[0]["result"])

    def test_process_that_ends_on_the_polite_signal_is_not_killed(self) -> None:
        self.register()
        self.clean()
        self.assertEqual([("machine-a", "TERM", "-500")], self.machines.sent)

    def test_group_with_an_agent_or_a_connection_gets_the_signal_on_the_pid_alone(self) -> None:
        self.register()
        self.machines.table["machine-a"].append(self.process(501, pgid=500, command="sshd: agent@pts/0"))
        self.clean()
        self.assertEqual([("machine-a", "TERM", "500")], self.machines.sent)

    def test_shallow_folder_is_never_removed(self) -> None:
        self.register(folder="/srv")
        self.clean()
        self.assertEqual([], self.machines.removed)

    def test_process_of_a_request_in_progress_is_protected_and_never_signaled(self) -> None:
        self.register(owner="web-shop")
        self.write_facts({"web-cart": "main", "web-shop": "build"})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"])
        self.clean()
        self.assertEqual([], self.machines.sent)

    def test_open_batch_naming_the_request_protects_its_process(self) -> None:
        self.register()
        self.write_facts(
            {"web-cart": "main"}, {"7": {"merged": False, "sequence": 7, "requests": ["web-cart"]}}
        )
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"])

    def test_reused_pid_is_protected(self) -> None:
        self.register()
        self.machines.table["machine-a"] = [self.process(500, started_at=self.now - 60)]
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"])
        self.machines.table["machine-a"] = [self.process(500, command="editor notes.txt")]
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"])

    def test_launcher_still_alive_within_its_deadline_protects_the_process(self) -> None:
        self.register(registered_at=self.now - 100)
        self.alive[111] = 1000.0
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"])

    def test_launcher_alive_past_deadline_and_grace_no_longer_protects(self) -> None:
        self.register(registered_at=self.now - 1800 - 600 - 1)
        self.alive[111] = 1000.0
        self.assertEqual(Verdict.SAFE, self.verdicts()["process:machine-a:500"])

    def test_launcher_pid_reused_by_another_process_counts_as_gone(self) -> None:
        self.register(registered_at=self.now - 100)
        self.alive[111] = 5000.0
        self.assertEqual(Verdict.SAFE, self.verdicts()["process:machine-a:500"])

    def test_unreadable_facts_make_a_process_uncertain(self) -> None:
        self.register()
        (self.home / "state" / "facts.json").write_text("{")
        self.assertEqual(Verdict.UNCERTAIN, self.verdicts()["process:machine-a:500"])

    def test_expired_reservation_live_one_and_reused_pid(self) -> None:
        reservations = [
            {"machine_id": "machine-a", "owner": "web-cart", "pid": 500, "process_started_at": self.now - 3600,
             "expires_at": self.now - 10},
            {"machine_id": "machine-a", "owner": "web-cart", "pid": 600, "process_started_at": self.now - 3600,
             "expires_at": self.now + 500},
            {"machine_id": "machine-a", "owner": "web-cart", "pid": 700, "process_started_at": self.now - 9000,
             "expires_at": self.now - 10},
        ]  # fmt: skip
        path = self.home / "machines" / "reservations.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(reservations))
        self.machines.table["machine-a"] = [self.process(500), self.process(600), self.process(700)]
        self.assertEqual(
            {"process:machine-a:500": Verdict.SAFE, "process:machine-a:700": Verdict.PROTECTED},
            self.verdicts(),
        )

    def test_reservation_of_an_owner_the_facts_do_not_know_is_uncertain(self) -> None:
        path = self.home / "machines" / "reservations.json"
        path.parent.mkdir(parents=True)
        reservation = {
            "machine_id": "machine-a",
            "owner": "ghost",
            "pid": 500,
            "process_started_at": self.now - 3600,
        }
        path.write_text(json.dumps([{**reservation, "expires_at": self.now - 1}]))
        self.assertEqual(Verdict.UNCERTAIN, self.verdicts()["process:machine-a:500"])

    def stray_setup(self, **changes: Any) -> None:
        self.configure(worktrees={"root": str(self.root / "trees")})
        values = {"cwd": str(self.root / "trees" / "web-cart" / "build"), "user": "agent"}
        self.machines.table["machine-a"] = [self.process(500, **{**values, **changes})]
        self.register(work_id="other", remote_pid=999)

    def test_process_left_in_the_worktree_of_a_finished_request_is_safe(self) -> None:
        self.stray_setup()
        self.assertEqual(Verdict.SAFE, self.verdicts()["process:machine-a:500"])

    def test_young_foreign_or_agent_process_in_a_finished_worktree_is_protected(self) -> None:
        for change in ({"started_at": self.now - 60}, {"user": "someone"}, {"command": "ssh machine-b"}):
            self.stray_setup(**change)
            self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"], change)

    def test_machine_that_cannot_be_listed_is_reported_and_never_assumed_empty(self) -> None:
        self.register()
        self.machines.down = {"machine-a"}
        audit = self.audit()
        self.assertEqual((), audit.entries)
        self.assertTrue(any("machine-a" in problem for problem in audit.problems))

    def test_signal_failure_is_recorded_and_the_other_items_still_go(self) -> None:
        self.register()
        self.register(work_id="job-2", remote_pid=501, folder="/srv/jobs/job-2")
        self.machines.table["machine-a"] = [self.process(500), self.process(501)]
        self.machines.kill_fails = {"-500"}
        _, execution = self.clean()
        self.assertEqual(["process:machine-a:500"], [item["id"] for item in execution.failed])
        self.assertEqual(["process:machine-a:501"], [item["id"] for item in execution.removed])

    def test_candidates_come_in_the_same_order_whatever_order_the_machines_list_them(self) -> None:
        self.register()
        self.register(work_id="job-2", remote_pid=501, folder="/srv/jobs/job-2")
        rows = [self.process(500), self.process(501)]
        self.machines.table["machine-a"] = rows
        first = [e.candidate.id for e in self.audit().entries]
        self.machines.table["machine-a"] = rows[::-1]
        self.assertEqual(first, [e.candidate.id for e in self.audit().entries])

    def test_registered_process_inside_finished_worktree_is_not_killed_as_stray(self) -> None:
        self.configure(worktrees={"root": str(self.root / "trees")})
        cwd = str(self.root / "trees" / "web-cart" / "build")
        self.machines.table["machine-a"] = [self.process(500, cwd=cwd)]
        self.register(registered_at=self.now - 100)
        self.alive[111] = 1000.0
        entries = self.audit().entries
        self.assertEqual(1, len(entries))
        self.assertEqual(Verdict.PROTECTED, entries[0].candidate.verdict)
        self.clean()
        self.assertEqual([], self.machines.sent)

    def test_expired_reservation_of_protected_command_is_never_signaled(self) -> None:
        path = self.home / "machines" / "reservations.json"
        path.parent.mkdir(parents=True)
        reservation = {
            "machine_id": "machine-a",
            "owner": "web-cart",
            "pid": 500,
            "process_started_at": self.now - 3600,
            "expires_at": self.now - 10,
        }
        path.write_text(json.dumps([reservation]))
        self.machines.table["machine-a"] = [self.process(500, command="sshd: agent@pts/0")]
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["process:machine-a:500"])
        self.clean()
        self.assertEqual([], self.machines.sent)

    def test_stray_process_in_unfinished_worktree_is_ignored(self) -> None:
        self.stray_setup()
        self.write_facts({"web-cart": "build"})
        self.assertEqual({}, self.verdicts())
        self.clean()
        self.assertEqual([], self.machines.sent)

    def test_unrelated_open_batch_and_merged_batch_do_not_block_orphan_process(self) -> None:
        self.register()
        batches = {
            "1": {"merged": True, "sequence": 1, "requests": ["web-cart"]},
            "2": {"merged": False, "sequence": 2, "requests": ["other"]},
        }
        self.write_facts({"web-cart": "main"}, batches)
        self.assertEqual(Verdict.SAFE, self.verdicts()["process:machine-a:500"])


class CaptureTests(GitCase):
    def setUp(self) -> None:
        super().setUp()
        self.captures = self.root / "captures"
        self.configure(captures={"roots": [str(self.captures)], "keep_merged_batches": 2})

    def picture(self, folder: str, name: str, age_days: float = 5, size: int = 10) -> Path:
        path = self.captures / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        stamp = self.now - age_days * DAY
        os.utime(path, (stamp, stamp))
        return path

    def merged_branch(self, name: str) -> None:
        git(self.repo, "branch", f"work/{name}", "main")

    def test_expired_files_of_a_merged_request_are_deleted_and_new_ones_stay(self) -> None:
        old, new = self.picture("web-cart", "old.png"), self.picture("web-cart", "new.png", age_days=1)
        self.picture("web-cart", "notes.txt")
        self.merged_branch("web-cart")
        self.write_facts({"web-cart": "main"})
        _, execution = self.clean()
        self.assertEqual((False, True), (old.exists(), new.exists()))
        self.assertEqual(10, execution.freed_bytes)
        self.assertTrue((self.captures / "web-cart" / "notes.txt").exists())

    def test_branch_not_in_main_protects_the_captures_of_a_finished_request(self) -> None:
        path = self.add_worktree("web-cart")
        self.commit(path, "unmerged")
        old = self.picture("web-cart", "old.png")
        self.write_facts({"web-cart": "main"})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["capture:" + str(self.captures / "web-cart")])
        self.clean()
        self.assertTrue(old.exists())

    def test_request_in_progress_or_unknown_keeps_its_captures(self) -> None:
        self.picture("web-shop", "a.png")
        self.picture("mystery", "a.png")
        self.write_facts({"web-shop": "review"})
        self.assertEqual({Verdict.PROTECTED}, set(self.verdicts().values()))

    def test_newest_merged_batches_and_open_batches_keep_their_captures(self) -> None:
        for number in (5, 6, 7, 8, 9):
            self.picture(str(number), "frame.png")
        batches = {str(n): {"merged": n != 9, "sequence": n, "requests": []} for n in (5, 6, 7, 8, 9)}
        self.write_facts({}, batches)
        verdicts = {Path(key).name: value for key, value in self.verdicts().items()}
        self.assertEqual(
            {
                "5": Verdict.SAFE,
                "6": Verdict.SAFE,
                "7": Verdict.PROTECTED,
                "8": Verdict.PROTECTED,
                "9": Verdict.PROTECTED,
            },
            verdicts,
        )

    def test_file_cited_by_an_unfinished_request_is_kept(self) -> None:
        cited, other = self.picture("web-cart", "shot.png"), self.picture("web-cart", "other.png")
        delivery = self.captures / "web-shop" / "DELIVERY.md"
        delivery.parent.mkdir()
        delivery.write_text("evidence: web-cart/shot.png")
        self.merged_branch("web-cart")
        self.configure(captures={"roots": [str(self.captures)], "citation_files": ["DELIVERY.md"]})
        self.write_facts({"web-cart": "main", "web-shop": "review"})
        self.clean()
        self.assertEqual((True, False), (cited.exists(), other.exists()))

    def test_file_cited_as_windows_writes_it_is_kept(self) -> None:
        cited, other = self.picture("web-cart", "shot.png"), self.picture("web-cart", "other.png")
        report = self.captures / "web-shop" / "report.json"
        report.parent.mkdir()
        report.write_text(json.dumps({"image": "web-cart\\Shot.png"}))
        self.merged_branch("web-cart")
        self.configure(captures={"roots": [str(self.captures)], "citation_files": ["report.json"]})
        self.write_facts({"web-cart": "main", "web-shop": "review"})
        self.clean()
        self.assertEqual((True, False), (cited.exists(), other.exists()))

    def test_a_capture_that_somebody_looks_at_does_not_keep_the_others(self) -> None:
        held, other = self.picture("web-cart", "a.png"), self.picture("web-cart", "b.png")
        self.merged_branch("web-cart")
        self.write_facts({"web-cart": "main"})

        def remove(path: Path) -> None:
            if path.name == held.name:
                raise PermissionError(13, "held")
            path.unlink()

        with mock.patch("astronous.safety.cleanup.captures.remove_file", remove):
            self.clean()
        self.assertEqual((True, False), (held.exists(), other.exists()))

    def test_folder_with_a_keep_marker_keeps_its_whole_tree(self) -> None:
        deep = self.picture("web-cart/run-1/frames", "a.png")
        (self.captures / "web-cart" / "run-1" / "verdict.json").write_text("{}")
        self.merged_branch("web-cart")
        self.configure(captures={"roots": [str(self.captures)], "keep_markers": ["verdict.json"]})
        self.write_facts({"web-cart": "main"})
        self.clean()
        self.assertTrue(deep.exists())

    def test_link_is_never_followed_or_deleted(self) -> None:
        target = self.root / "shared.png"
        target.write_bytes(b"shared")
        (self.captures / "web-cart").mkdir(parents=True)
        (self.captures / "web-cart" / "link.png").symlink_to(target)
        self.merged_branch("web-cart")
        os.utime(target, (self.now - 9 * DAY, self.now - 9 * DAY))
        self.write_facts({"web-cart": "main"})
        self.assertEqual({}, self.verdicts())
        self.clean()
        self.assertTrue(target.exists())
        self.assertTrue((self.captures / "web-cart" / "link.png").is_symlink())

    def test_deleting_never_removes_a_link_even_if_the_audit_listed_one(self) -> None:
        target = self.root / "shared.png"
        target.write_bytes(b"shared")
        link = self.root / "link.png"
        link.symlink_to(target)
        listed = Candidate(
            "capture:x",
            Kind.CAPTURE,
            str(self.root),
            "x",
            Findings(),
            files=(CaptureFile(str(link), 6, True),),
        )
        delete(self.context(), listed)
        self.assertTrue(link.is_symlink())

    def test_heaviest_kind_goes_first_and_files_inside_retention_go_only_while_the_disk_is_low(self) -> None:
        raw, png = (
            self.picture("web-cart", "z.ppm", age_days=0.1),
            self.picture("web-cart", "b.png", age_days=0.1),
        )
        self.merged_branch("web-cart")
        self.write_facts({"web-cart": "main"})
        self.configure(captures={"roots": [str(self.captures)], "free_disk_goal_gb": 5})
        self.free_bytes = 100e9
        self.assertEqual({}, self.verdicts())
        self.services = lambda: Services(  # type: ignore[method-assign]
            run=self.machines, clock=lambda: self.now, sleep=lambda s: None, local_start=self.alive.get,
            free_bytes=lambda path: int(10e9 if not raw.exists() else 1e9), own_pid=1, own_group=999_999, user="agent",
        )  # fmt: skip
        audit = self.audit()
        self.assertEqual(["z.ppm", "b.png"], [Path(f.path).name for f in audit.entries[0].candidate.files])
        self.clean()
        self.assertEqual((False, True), (raw.exists(), png.exists()))

    def test_audit_lists_what_it_would_free_without_deleting(self) -> None:
        old = self.picture("web-cart", "old.png", size=2000)
        self.merged_branch("web-cart")
        self.write_facts({"web-cart": "main"})
        audit = self.audit()
        self.assertEqual(2000, audit.reclaimable_bytes)
        self.assertTrue(old.exists())

    def test_in_progress_request_keeps_captures_even_when_branch_is_in_main(self) -> None:
        old = self.picture("web-shop", "old.png")
        self.merged_branch("web-shop")
        self.write_facts({"web-shop": "review"})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["capture:" + str(self.captures / "web-shop")])
        self.clean()
        self.assertTrue(old.exists())

    def test_unreadable_facts_make_captures_uncertain(self) -> None:
        self.picture("web-cart", "old.png")
        self.merged_branch("web-cart")
        (self.home / "state" / "facts.json").parent.mkdir(parents=True, exist_ok=True)
        (self.home / "state" / "facts.json").write_text("{")
        self.assertEqual(Verdict.UNCERTAIN, self.verdicts()["capture:" + str(self.captures / "web-cart")])

    def test_symlinked_capture_folder_pointing_outside_root_is_never_deleted(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        kept = outside / "keep.png"
        kept.write_bytes(b"secret")
        stamp = self.now - 5 * DAY
        os.utime(kept, (stamp, stamp))
        self.captures.mkdir(parents=True, exist_ok=True)
        (self.captures / "web-cart").symlink_to(outside)
        self.merged_branch("web-cart")
        self.write_facts({"web-cart": "main"})
        self.assertEqual({}, self.verdicts())
        self.clean()
        self.assertTrue(kept.exists())

    def test_gb_brake_stops_after_processes_and_the_capture_that_would_pass_it(self) -> None:
        small = self.picture("web-a", "small.png", size=600)
        large = self.picture("web-b", "large.png", size=1200)
        self.merged_branch("web-a")
        self.merged_branch("web-b")
        self.write_facts({"web-a": "main", "web-b": "main"})
        self.machines.table["machine-a"] = [self.process(500)]
        Register(self.home / "cleanup").add(self.registered(owner="web-a"))
        self.configure(limits={"max_items_per_run": 10, "max_gb_per_run": 1e-6})
        _, execution = self.clean()
        removed_ids = [item["id"] for item in execution.removed]
        self.assertEqual(["process:machine-a:500", f"capture:{self.captures / 'web-a'}"], removed_ids)
        self.assertEqual((False, True), (small.exists(), large.exists()))
        self.assertIn("volume brake", execution.kept[0]["reason"])


class RunGuardTests(GitCase):
    def test_old_facts_refuse_to_remove_and_still_allow_listing(self) -> None:
        path = self.add_worktree("web-cart")
        self.facts_age = 30
        self.write_facts({"web-cart": "main"})
        with self.assertRaises(FactsStaleError):
            self.clean()
        self.assertTrue(path.exists())
        self.assertTrue(self.audit().facts_stale)

    def test_missing_facts_refuse_to_remove(self) -> None:
        with self.assertRaises(FactsStaleError):
            self.clean()

    def test_second_run_is_refused_while_the_first_holds_the_lock(self) -> None:
        self.write_facts({})
        lock = self.home / "cleanup" / "lock"
        lock.parent.mkdir(parents=True)
        with lock.open("a") as held:
            lock_file(held)
            with self.assertRaises(BusyError):
                self.clean()
        self.clean()

    def test_registering_and_releasing_remote_work(self) -> None:
        self.write_facts({})
        self.machines.table["machine-a"] = [self.process(500)]
        self.alive[111] = 1000.0
        launch = Launch("job-1", "machine-a", "web-cart", 111, 500, "render", "/srv/jobs/job-1", 1800)
        work = register_work(self.context(), launch)
        self.assertEqual((1000.0, self.now - 3600), (work.local_started_at, work.remote_started_at))
        self.assertEqual([work], Register(self.home / "cleanup").all())
        self.assertTrue(Register(self.home / "cleanup").release("job-1"))
        self.assertFalse(Register(self.home / "cleanup").release("job-1"))
        with self.assertRaises(ConfigError):
            register_work(
                self.context(), Launch("job-2", "machine-a", "web-cart", 111, 9, "render", "/srv/jobs/j", 60)
            )


class ConfigAndCommandTests(CleanupCase):
    def run_cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()):
            code = main(
                argv, environ={"ASTRONOUS_HOME": str(self.home)}, stdout=out, services=self.services()
            )
        return code, out.getvalue()

    def test_user_settings_lay_over_the_defaults_section_by_section(self) -> None:
        self.configure(limits={"max_items_per_run": 3})
        config = self.context().config
        self.assertEqual((3, 40.0), (config.limits.max_items_per_run, config.limits.max_gb_per_run))
        self.assertEqual(("origin/main",), config.git.main_refs)

    def test_unknown_or_invalid_settings_are_refused_with_the_key_named(self) -> None:
        for sections, text in (
            ({"limits": {"max_items": 3}}, "max_items"),
            ({"limit": {}}, "limit"),
            ({"limits": {"max_items_per_run": 0}}, "limits.max_items_per_run"),
            ({"limits": {"max_gb_per_run": float("nan")}}, "limits.max_gb_per_run"),
            ({"worktrees": {"owner_pattern": "(?P<id>.+)"}}, "owner"),
            ({"processes": {"remote_command": ["ssh"]}}, "{machine}"),
            ({"captures": {"extensions": ["png"]}}, "dot"),
        ):
            self.sections = sections
            with self.assertRaises(ConfigError, msg=str(sections)) as caught:
                self.context()
            self.assertIn(text, str(caught.exception))

    def test_malformed_facts_are_unreadable_and_say_why(self) -> None:
        path = self.home / "state" / "facts.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"requests": {"web-cart": {"stage": 3}}}))
        facts = self.context().facts
        self.assertFalse(facts.readable)
        self.assertIn("unexpected shape", facts.problem)

    def test_clean_lists_by_default_and_exit_codes_tell_why_apply_refused(self) -> None:
        self.write_facts({})
        code, text = self.run_cli("clean")
        self.assertEqual(0, code)
        self.assertIn("0 safe, 0 protected, 0 uncertain", text)
        self.facts_age = 60
        self.write_facts({})
        self.assertEqual(3, self.run_cli("clean", "--apply")[0])
        lock = self.home / "cleanup" / "lock"
        with lock.open("a") as held:
            lock_file(held)
            self.write_facts({})
            self.facts_age = 1
            self.write_facts({})
            self.assertEqual(4, self.run_cli("clean", "--apply")[0])

    def test_bad_settings_exit_with_two(self) -> None:
        settings = self.home / "config" / "cleanup.yaml"
        settings.parent.mkdir(parents=True)
        settings.write_text("limits: {nope: 1}")
        self.assertEqual(2, self.run_cli("space")[0])

    def test_missing_explicit_config_exits_two_and_names_path(self) -> None:
        missing = self.root / "nope.yaml"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(
                ["--config", str(missing), "space"],
                environ={"ASTRONOUS_HOME": str(self.home)},
                stdout=io.StringIO(),
                services=self.services(),
            )
        self.assertEqual(2, code)
        self.assertIn(str(missing), err.getvalue())
        self.assertIn("does not exist", err.getvalue())

    def test_register_release_and_space_commands(self) -> None:
        self.machines.table["machine-a"] = [self.process(500)]
        self.alive[111] = 1000.0
        register = ["register", "--work-id", "job-1", "--machine", "machine-a", "--owner", "web-cart"]
        register += ["--local-pid", "111", "--remote-pid", "500", "--command-prefix", "render"]
        register += ["--folder", "/srv/jobs/job-1", "--deadline-seconds", "60"]
        self.assertEqual((0, "job-1\n"), self.run_cli(*register))
        self.assertEqual((0, "released\n"), self.run_cli("release", "--work-id", "job-1"))
        code, text = self.run_cli("space")
        self.assertEqual(0, code)
        self.assertFalse(json.loads(text)["below_goal"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(2, self.run_cli("register", *register[1:7], "--local-pid", "9", "--remote-pid", "500",
                                             "--command-prefix", "r", "--folder", "/a/b/c/d", "--deadline-seconds", "1")[0])  # fmt: skip


class ReviewRegressionTests(GitCase):
    def test_fewer_merged_batches_than_keep_limit_are_all_protected(self) -> None:
        captures = self.root / "captures"
        self.configure(captures={"roots": [str(captures)], "keep_merged_batches": 3})
        for number in ("1", "2"):
            shot = captures / number / "frame.png"
            shot.parent.mkdir(parents=True)
            shot.write_bytes(b"img")
            os.utime(shot, (self.now - 5 * DAY, self.now - 5 * DAY))
        batches = {
            "1": {"merged": True, "sequence": 1, "requests": []},
            "2": {"merged": True, "sequence": 2, "requests": []},
        }
        self.write_facts({}, batches)
        self.clean()
        self.assertTrue((captures / "1" / "frame.png").exists())
        self.assertTrue((captures / "2" / "frame.png").exists())

    def test_folder_with_parent_traversal_is_never_removed(self) -> None:
        self.write_facts({"web-cart": "main"})
        self.machines.table["machine-a"] = [self.process(500)]
        for folder in ("/etc/x/..", "/srv/user/..", "/a/b/c/../../.."):
            with self.subTest(folder=folder):
                self.machines.removed.clear()
                self.machines.table["machine-a"] = [self.process(500)]
                Register(self.home / "cleanup").add(self.registered(folder=folder))
                self.clean()
                self.assertEqual([], self.machines.removed)

    def test_symlink_to_sibling_protected_or_active_worktree_is_protected(self) -> None:
        target = self.add_worktree("release-1")
        self.commit(target, "rel")
        git(target, "push", "-q", "origin", "work/release-1")
        self.merge_into_main("release-1")
        (self.trees / "web-cart").symlink_to(target)
        self.configure(worktrees={"root": str(self.trees), "protected": ["release-*"]})
        self.write_facts({"web-cart": "main", "release-1": "build"})
        self.assertEqual(Verdict.PROTECTED, self.verdicts()["worktree:web-cart"])
        self.clean()
        self.assertTrue(target.exists())

    def test_symlink_capture_folder_to_sibling_active_folder_is_not_deleted(self) -> None:
        captures = self.root / "captures"
        self.configure(captures={"roots": [str(captures)]})
        active_shot = captures / "web-shop" / "keep.png"
        active_shot.parent.mkdir(parents=True)
        active_shot.write_bytes(b"important")
        os.utime(active_shot, (self.now - 5 * DAY, self.now - 5 * DAY))
        (captures / "web-cart").symlink_to(captures / "web-shop")
        git(self.repo, "branch", "work/web-cart", "main")
        self.write_facts({"web-cart": "main", "web-shop": "build"})
        self.clean()
        self.assertTrue(active_shot.exists())

    def test_reopened_request_or_late_citation_after_audit_is_kept(self) -> None:
        path = self.add_worktree("web-cart")
        self.commit(path, "done")
        git(path, "push", "-q", "origin", "work/web-cart")
        self.merge_into_main("web-cart")
        captures = self.root / "captures"
        shot = captures / "web-cart" / "frame.png"
        shot.parent.mkdir(parents=True)
        shot.write_bytes(b"img")
        os.utime(shot, (self.now - 5 * DAY, self.now - 5 * DAY))
        self.configure(captures={"roots": [str(captures)], "citation_files": ["DELIVERY.md"]})
        self.write_facts({"web-cart": "main", "web-shop": "review"})
        ctx = self.context()
        audit = list_candidates(ctx, Scope())
        self.write_facts({"web-cart": "build", "web-shop": "review"})
        delivery = captures / "web-shop" / "DELIVERY.md"
        delivery.parent.mkdir(parents=True)
        delivery.write_text("keep: web-cart/frame.png")
        execute(ctx, audit, wide=False)
        self.assertTrue(path.exists())
        self.assertTrue(shot.exists())

    def test_stray_cleanup_protects_open_batch_live_reservation_and_unanchored_paths(self) -> None:
        self.configure(worktrees={"root": str(self.trees)})
        self.write_facts(
            {"web-cart": "main", "web-shop": "main"},
            {"7": {"merged": False, "sequence": 7, "requests": ["web-cart"]}},
        )
        reservations = [
            {
                "machine_id": "local",
                "owner": "web-shop",
                "pid": 601,
                "process_started_at": self.now - 3600,
                "expires_at": self.now + 600,
            }
        ]
        res_file = self.home / "machines" / "reservations.json"
        res_file.parent.mkdir(parents=True)
        res_file.write_text(json.dumps(reservations))
        self.machines.table["local"] = [
            self.process(600, cwd=str(self.trees / "web-cart"), user="agent"),
            self.process(601, cwd=str(self.trees / "web-shop"), user="agent"),
            self.process(602, cwd="/tmp", command=f"tool /other{self.trees}/web-shop/file", user="agent"),
        ]
        self.clean(Scope(frozenset({Kind.PROCESS})))
        self.assertEqual([], self.machines.sent)


if __name__ == "__main__":
    unittest.main()

"""Behavior of the workspace pool: what an agent receives, what it can never receive, and what survives a crash."""

import contextlib
import json
import os
import signal
import subprocess
import sys
import unittest
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.common.files import write_json
from astronous.common.trees import long_form
from astronous.execution.workspaces import (
    CacheAccess,
    LeaseError,
    NoRoomError,
    PrepareError,
    Project,
    Start,
    WorkspaceError,
)
from astronous.execution.workspaces.model import Copy, State
from tests.unit.workspaces_world import INSTALL, UNLIMITED, PoolCase, git, link_target, python

KILLED = -signal.SIGKILL if hasattr(signal, "SIGKILL") else signal.SIGTERM
"""What a killed process returns: Windows has no signals, and gives the number `os.kill` passed on as its exit code."""


class HandingOut(PoolCase):
    def test_ready_copy_is_given_without_running_a_prepare_command(self) -> None:
        self.assertEqual(self.pool.warm(self.project, self.base).ready, 2)
        self.commands.clear()
        workspace = self.pool.lease(self.ask("job-1"))
        self.assertEqual((workspace.start, self.commands), (Start.READY, []))
        self.assertEqual((workspace.path / "installed/library").read_text(), "v1")
        self.assertEqual(git(workspace.path, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(workspace.path, "status", "--porcelain"), "")

    def test_copy_moves_to_the_commit_asked_for(self) -> None:
        self.pool.warm(self.project, self.base)
        newer = self.commit({"app.txt": "two"})
        workspace = self.pool.lease(self.ask("job-1", newer))
        self.assertEqual((workspace.start, (workspace.path / "app.txt").read_text()), (Start.READY, "two"))

    def test_template_is_copied_when_no_copy_is_ready(self) -> None:
        project = replace(self.project, ready=0)
        self.pool.warm(project, self.base)
        self.commands.clear()
        workspace = self.pool.lease(self.ask("job-1", project=project))
        self.assertEqual((workspace.start, self.commands), (Start.COPIED, []))
        self.assertEqual((workspace.path / "installed/library").read_text(), "v1")

    def test_other_lock_file_never_receives_the_old_installation(self) -> None:
        self.pool.warm(self.project, self.base)
        changed = self.commit({"deps.lock": "v2"})
        workspace = self.pool.lease(self.ask("job-1", changed))
        self.assertEqual(workspace.start, Start.ALONE)
        self.assertEqual((workspace.path / "installed/library").read_text(), "v2")

    def test_same_holder_gets_its_copy_again_with_its_work(self) -> None:
        first = self.pool.lease(self.ask("job-1"))
        (first.path / "app.txt").write_text("in progress")
        again = self.open().lease(self.ask("job-1"))
        self.assertEqual((again.path, (again.path / "app.txt").read_text()), (first.path, "in progress"))
        self.assertEqual(self.pool.find("job-1"), first.path)
        with self.assertRaisesRegex(LeaseError, "already has a workspace of web-shop"):
            self.pool.lease(self.ask("job-1", project=replace(self.project, name="other")))

    def test_failed_preparation_of_a_request_still_gives_a_clean_checkout(self) -> None:
        script = "import pathlib, sys; pathlib.Path('app.txt').write_text('bad'); print('no such package'); sys.exit(4)"
        broken = replace(self.project, prepare=(python(script),))
        workspace = self.pool.lease(self.ask("job-1", project=broken))
        self.assertIn("no such package", workspace.problem)
        self.assertEqual((workspace.path / "app.txt").read_text(), "one")

    def test_unknown_commit_leaves_nothing_behind(self) -> None:
        for commit in ("0" * 40, "--help", "main"):
            with self.subTest(commit), self.assertRaises(WorkspaceError):
                self.pool.lease(self.ask("job-1", commit))
        self.assertEqual(self.states(), [])

    def test_paths_written_by_an_installer_name_the_copy(self) -> None:
        self.pool.warm(self.project, self.base)
        tree = self.pool.lease(self.ask("job-1")).path
        self.assertEqual((tree / "installed/tool").read_text(), f"#!{tree}/installed/python\n")
        self.assertEqual(link_target(tree / "installed/link"), tree / "installed/library")
        self.assertTrue(os.access(tree / "installed/tool", os.X_OK))

    def test_copies_in_use_have_names_of_their_own_that_stay(self) -> None:
        self.pool.warm(self.project, self.base)
        ready, copied, alone = (
            self.pool.lease(self.ask("job-1")).path,
            [self.pool.lease(self.ask(f"job-{number}")).path for number in (2, 3)],
            self.pool.lease(self.ask("job-4", self.commit({"deps.lock": "v2"}))).path,
        )
        paths = [ready, *copied, alone]
        names = {path.resolve().name for path in paths}
        self.assertEqual(len(names), 4)
        self.assertTrue(all(name.startswith("web-shop-") for name in names), names)
        self.assertEqual([self.open().find(f"job-{number}") for number in (1, 2, 3, 4)], paths)

    def make_old(self, copy: Copy) -> None:
        """Give a copy the folder and the record it would have from before the names were unique."""
        folder = self.pool.store.folder(copy.id)
        self.pool.store.tree(copy).rename(folder / "tree")
        record = json.loads((folder / "copy.json").read_text())
        del record["tree"]
        (folder / "copy.json").write_text(json.dumps(record))

    def test_copy_with_the_old_name_keeps_its_work_and_a_waiting_one_is_replaced(self) -> None:
        self.pool.warm(self.project, self.base)
        self.pool.lease(self.ask("job-1"))
        for copy in self.pool.store.copies():
            self.make_old(copy)
        old = self.pool.lease(self.ask("job-1")).path
        self.assertEqual(old.name, "tree")
        (old / "draft").write_text("draft")
        self.assertNotEqual(self.pool.lease(self.ask("job-2")).path.name, "tree")
        self.pool.warm(self.project, self.base)
        self.assertEqual([copy.holder for copy in self.pool.store.copies() if copy.tree == "tree"], ["job-1"])
        self.assertIn("never committed", self.pool.release("job-1").kept)
        self.assertEqual((old / "draft").read_text(), "draft")


class Isolation(PoolCase):
    def test_nothing_an_agent_left_reaches_the_next_one(self) -> None:
        self.pool.warm(self.project, self.base)
        first = self.pool.lease(self.ask("job-1"))
        (first.path / "installed/library").write_text("poison")
        (first.path / "hidden.log").write_text("poison")
        git(first.path, "config", "alias.status", "!false")
        (first.path / ".git/hooks").mkdir(exist_ok=True)
        (first.path / ".git/hooks/post-checkout").write_text("#!/bin/sh\n")
        Path(first.environment["TMPDIR"], "note").write_text("poison")
        self.assertEqual(self.pool.release("job-1").kept, "")
        self.pool.warm(self.project, self.base)
        for holder in ("job-2", "job-3", "job-4"):
            following = self.pool.lease(self.ask(holder))
            self.assertNotEqual(following.id, first.id)
            self.assertEqual((following.path / "installed/library").read_text(), "v1")
            self.assertFalse((following.path / "hidden.log").exists())
            self.assertFalse((following.path / ".git/hooks/post-checkout").exists())
            self.assertNotIn("alias", (following.path / ".git/config").read_text())
            self.assertEqual(list(Path(following.environment["TMPDIR"]).iterdir()), [])
        self.assertFalse(first.path.exists())

    def test_files_linked_from_a_cache_are_not_shared_with_agents(self) -> None:
        script = "import os, pathlib; c = pathlib.Path(os.environ['TOOL_CACHE'], 'x'); c.write_text('good'); os.link(c, 'x.log')"
        project = replace(
            self.project,
            prepare=((sys.executable, "-c", script),),
            caches={"TOOL_CACHE": CacheAccess.READ_ONLY},
        )
        self.pool.warm(project, self.base)
        workspace = self.pool.lease(self.ask("job-1", project=project))
        (workspace.path / "x.log").write_text("poison")
        self.assertEqual(Path(workspace.environment["TOOL_CACHE"], "x").read_text(), "good")
        self.assertEqual(
            (self.pool.lease(self.ask("job-2", project=project)).path / "x.log").read_text(), "good"
        )

    def test_only_the_base_writes_to_the_shared_cache(self) -> None:
        script = "import os, pathlib; pathlib.Path(os.environ['TOOL_CACHE'], pathlib.Path('deps.lock').read_text()).touch()"
        project = replace(
            self.project,
            prepare=((sys.executable, "-c", script),),
            caches={"TOOL_CACHE": CacheAccess.READ_ONLY, "OTHER": CacheAccess.PRIVATE},
        )
        self.pool.warm(project, self.base)
        self.commands.clear()
        workspace = self.pool.lease(self.ask("job-1", self.commit({"deps.lock": "evil"}), project))
        shared = Path(workspace.environment["TOOL_CACHE"])
        self.assertEqual([command.trusted for command in self.commands], [False])
        self.assertEqual([path.name for path in shared.iterdir()], ["v1"])
        self.assertEqual(workspace.read_only, (shared,))
        self.assertEqual(shared.stat().st_mode & 0o222, 0)
        if (
            sys.platform == "win32" or os.geteuid() != 0
        ):  # The mode stops no file of an administrator of Linux.
            with self.assertRaises(PermissionError):
                (shared / "evil").touch()
        self.assertTrue(Path(workspace.environment["OTHER"]).is_relative_to(workspace.path.parent))

    def test_the_base_writes_again_to_a_closed_cache(self) -> None:
        script = "import os, pathlib; pathlib.Path(os.environ['TOOL_CACHE'], pathlib.Path('deps.lock').read_text()).touch()"
        project = replace(
            self.project,
            prepare=((sys.executable, "-c", script),),
            caches={"TOOL_CACHE": CacheAccess.READ_ONLY},
        )
        self.pool.warm(project, self.base)
        newer = self.commit({"deps.lock": "v2"})
        self.pool.warm(project, newer)
        shared = Path(self.pool.lease(self.ask("job-1", newer, project)).environment["TOOL_CACHE"])
        self.assertEqual(sorted(path.name for path in shared.iterdir()), ["v1", "v2"])

    def test_cache_above_its_limit_is_emptied(self) -> None:
        project = replace(
            self.project,
            prepare=(
                python(
                    "import os, pathlib; pathlib.Path(os.environ['TOOL_CACHE'], 'big').write_bytes(bytes(100000))"
                ),
            ),
            caches={"TOOL_CACHE": CacheAccess.READ_ONLY},
        )
        pool = self.open(replace(UNLIMITED, cache=50_000))
        pool.warm(project, self.base)
        workspace = pool.lease(self.ask("job-1", project=project))
        self.assertEqual(workspace.read_only, ())
        self.assertTrue(Path(workspace.environment["TOOL_CACHE"]).is_relative_to(workspace.path.parent))
        self.assertFalse((pool.store.root / "caches/web-shop").exists())

    def test_prepare_commands_see_only_the_named_variables(self) -> None:
        project = replace(self.project, inherit=("NAMED_TOKEN",), environment={"MODE": "ci"})
        with mock.patch.dict(os.environ, {"NAMED_TOKEN": "a", "UNNAMED_TOKEN": "b"}):
            self.pool.warm(project, self.base)
        seen = self.commands[0].environment
        self.assertEqual((seen["NAMED_TOKEN"], seen["MODE"]), ("a", "ci"))
        self.assertNotIn("UNNAMED_TOKEN", seen)

    def test_settings_written_by_an_agent_run_nothing_when_the_copy_returns(self) -> None:
        tree = self.pool.lease(self.ask("job-1")).path
        trap = self.home / "trap"
        git(tree, "config", "filter.trap.clean", f"touch {trap}; cat")
        git(tree, "config", "core.fsmonitor", f"touch {trap}; false")
        (tree / ".gitattributes").write_text("* filter=trap\n")
        (tree / "app.txt").write_text("changed")
        self.assertIn("never committed", self.pool.release("job-1").kept)
        self.assertFalse(trap.exists())


class TakingBack(PoolCase):
    def work(self, holder: str) -> Path:
        tree = self.pool.lease(self.ask(holder)).path
        (tree / "app.txt").write_text(holder)
        return tree

    def test_unpublished_work_is_kept_until_a_person_discards_it(self) -> None:
        def commit_it(tree: Path) -> None:
            git(tree, "commit", "--quiet", "--all", "--message=work")

        def hide_on_a_branch(tree: Path) -> None:
            git(tree, "switch", "--quiet", "--create", "side")
            commit_it(tree)
            git(tree, "switch", "--quiet", "--detach", self.base)

        def lose_the_repository(tree: Path) -> None:
            (tree / ".git").rename(tree / "elsewhere")

        def damage_the_head(tree: Path) -> None:
            (tree / ".git/HEAD").write_text("garbage")

        cases = {
            "edited": lambda tree: None,
            "committed": commit_it,
            "branch": hide_on_a_branch,
            "stash": lambda tree: git(tree, "stash"),
            "replaced": lose_the_repository,
            "damaged": damage_the_head,
        }
        for name, leave in cases.items():
            with self.subTest(name):
                tree = self.work(name)
                leave(tree)
                returned = self.pool.release(name)
                self.assertTrue(returned.kept)
                self.pool.recover()
                self.assertTrue(tree.exists())
                self.assertTrue(self.pool.discard(returned.id))
                self.assertFalse(tree.exists())

    def test_published_work_lets_the_copy_go(self) -> None:
        tree = self.work("job-1")
        git(tree, "commit", "--quiet", "--all", "--message=work")
        git(self.repository, "fetch", "--quiet", str(tree), "+HEAD:refs/kept/job-1")
        self.assertEqual(self.pool.release("job-1").kept, "")
        self.assertFalse(tree.exists())
        with self.assertRaises(LeaseError):
            self.pool.release("job-1")

    def test_damaged_copy_is_never_mistaken_for_the_repository_around_the_pool(self) -> None:
        self.base = self.commit({".gitignore": "pool/\n"})
        self.pool = self.open(root=self.repository / "pool")
        (self.work("job-1") / ".git/HEAD").write_text("garbage")
        self.assertIn("cannot be checked", self.pool.release("job-1").kept)

    def test_discard_deletes_a_tree_that_forbids_it(self) -> None:
        tree = self.work("reviewer")
        (tree / "locked").mkdir()
        (tree / "locked/file").touch()
        (tree / "locked").chmod(0o500)
        self.assertTrue(self.pool.discard("reviewer"))
        self.assertEqual((self.states(), list((self.home / "pool/trash").iterdir())), ([], []))
        self.assertFalse(self.pool.discard("reviewer"))

    def test_ended_lease_returns_unless_it_was_renewed(self) -> None:
        self.pool.lease(self.ask("gone"))
        alive = self.pool.lease(self.ask("alive")).path
        worked = self.work("worked")
        self.clock.now += 60
        self.assertEqual(self.pool.renew(["alive", "nobody"]), {"alive"})
        self.clock.now += 60
        done = self.pool.recover()
        self.assertEqual((len(done.removed), len(done.kept)), (1, 1))
        self.assertTrue(alive.exists() and worked.exists())


class Warming(PoolCase):
    def test_second_warm_changes_nothing(self) -> None:
        self.assertTrue(self.pool.warm(self.project, self.base).built)
        before = [copy.id for copy in self.pool.store.copies()]
        self.commands.clear()
        self.assertFalse(self.pool.warm(self.project, self.base).built)
        self.assertEqual(([copy.id for copy in self.pool.store.copies()], self.commands), (before, []))

    def test_ready_copies_follow_the_base(self) -> None:
        self.pool.warm(self.project, self.base)
        newer = self.commit({"app.txt": "two"})
        self.assertFalse(self.pool.warm(self.project, newer).built)
        self.assertEqual({copy.commit for copy in self.pool.store.copies()}, {newer})

    def test_new_lock_file_replaces_the_ready_copies(self) -> None:
        self.pool.warm(self.project, self.base)
        newer = self.commit({"deps.lock": "v2"})
        self.assertTrue(self.pool.warm(self.project, newer).built)
        workspace = self.pool.lease(self.ask("job-1", newer))
        self.assertEqual(
            (workspace.start, (workspace.path / "installed/library").read_text()), (Start.READY, "v2")
        )
        self.assertEqual(self.pool.lease(self.ask("job-2")).start, Start.COPIED)

    def test_key_changes_with_every_fact_that_decides_the_result(self) -> None:
        self.pool.warm(self.project, self.base)
        version = self.home / "version"
        version.write_text("1")
        variants = (
            replace(self.project, prepare=((sys.executable, "-c", INSTALL + ";print()"),)),
            replace(self.project, environment={"MODE": "ci"}),
            replace(
                self.project, versions=(python("import sys; print(open(sys.argv[1]).read())", str(version)),)
            ),
        )
        for project in variants:
            self.assertTrue(self.pool.warm(project, self.base).built)
        version.write_text("2")
        self.assertTrue(self.pool.warm(variants[2], self.base).built)

    def test_misspelled_key_file_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "no file fits 'dep.lock'"):
            self.pool.warm(replace(self.project, key_files=("dep.lock",)), self.base)

    def test_commands_that_change_the_project_are_refused(self) -> None:
        project = replace(self.project, prepare=(python("open('deps.lock', 'a').write('x')"),))
        with self.assertRaisesRegex(PrepareError, "changed files of the project: deps.lock"):
            self.pool.warm(project, self.base)
        self.assertEqual(self.pool.store.templates(), {})

    def test_failed_commands_wait_before_they_run_again(self) -> None:
        project = replace(self.project, prepare=(python("import sys; print('broken mirror'); sys.exit(3)"),))
        for _ in range(3):
            with self.assertRaisesRegex(PrepareError, "broken mirror"):
                self.pool.warm(project, self.base)
        self.assertEqual(len(self.commands), 1)
        self.clock.now += 61
        with self.assertRaises(PrepareError):
            self.pool.warm(project, self.base)
        self.assertEqual(len(self.commands), 2)

    def test_project_without_commands_needs_no_configuration(self) -> None:
        plain = Project("plain", self.repository, base="main", ready=1)
        self.assertEqual(self.pool.warm(plain, self.base).ready, 1)
        self.assertEqual(self.pool.lease(self.ask("job-1", project=plain)).start, Start.READY)


class Room(PoolCase):
    def test_lease_removes_the_oldest_unused_copy_only(self) -> None:
        other = replace(self.project, name="other")
        pool = self.open(replace(UNLIMITED, copies=4))
        pool.warm(other, self.base)
        used = pool.lease(self.ask("job-1", project=other)).path
        self.clock.now += 10
        pool.warm(self.project, self.base)
        self.clock.now += 10
        for holder in ("job-2", "job-3", "job-4"):
            pool.lease(self.ask(holder))
        self.assertTrue(used.exists())
        with self.assertRaisesRegex(NoRoomError, "4 copies, 0 of them kept"):
            pool.lease(self.ask("job-5"))

    def test_warming_one_project_never_takes_the_ready_copies_of_another(self) -> None:
        pool = self.open(replace(UNLIMITED, copies=3))
        pool.warm(self.project, self.base)
        done = pool.warm(replace(self.project, name="other"), self.base)
        self.assertEqual((done.ready, done.missing), (1, 1))
        self.assertEqual(pool.warm(self.project, self.base).ready, 2)

    def test_kept_work_is_never_removed_to_make_room(self) -> None:
        pool = self.open(replace(UNLIMITED, copies=1))
        tree = pool.lease(self.ask("job-1")).path
        (tree / "app.txt").write_text("work")
        pool.release("job-1")
        with self.assertRaisesRegex(NoRoomError, "1 of them kept"):
            pool.lease(self.ask("job-2"))
        self.assertEqual((tree / "app.txt").read_text(), "work")

    def test_full_disk_stops_new_copies(self) -> None:
        pool = self.open(replace(UNLIMITED, keep_free=1 << 60))
        with self.assertRaisesRegex(NoRoomError, "free"):
            pool.lease(self.ask("job-1"))

    def test_savings_compare_the_start_with_and_without_the_pool(self) -> None:
        slow = replace(self.project, prepare=(python("import time; time.sleep(0.4)"),))
        self.pool.warm(slow, self.base)
        self.pool.lease(self.ask("job-1", project=slow))
        waited = self.pool.savings.read()["web-shop"][Start.READY]
        self.assertEqual(waited.starts, 1)
        self.assertGreater(waited.without_pool, 0.4)
        self.assertAlmostEqual(waited.saved, waited.without_pool - waited.seconds)


class AfterACrash(PoolCase):
    def test_half_made_copies_and_templates_are_removed(self) -> None:
        self.pool.warm(self.project, self.base)
        store = self.pool.store
        half, ready = store.copies()
        store.save(replace(half, state=State.BUILDING, holder="job-1"))
        (store.root / "copies/empty").mkdir()
        (store.root / "building/half").mkdir()
        (store.root / "templates/broken").mkdir()
        self.assertEqual(self.open().recover().removed, tuple(sorted(("empty", "half", "broken", half.id))))
        self.assertEqual([copy.id for copy in store.copies()], [ready.id])
        self.assertEqual(self.pool.lease(self.ask("job-1")).id, ready.id)

    def test_work_of_a_live_process_is_left_alone(self) -> None:
        with self.pool.store.lock():
            copy, claim = self.pool.store.add(Copy("", "web-shop", State.BUILDING, holder="job-1"))
        folder, building = self.pool.store.new_building()
        self.assertEqual(self.pool.recover().removed, ())
        with self.assertRaisesRegex(LeaseError, "being prepared"):
            self.pool.lease(self.ask("job-1"))
        claim.end()
        building.end()
        self.assertEqual(self.pool.recover().removed, tuple(sorted((copy.id, folder.name))))

    def test_copy_that_can_be_taken_never_looks_busy(self) -> None:
        lock, busy = self.pool.store.lock, []

        @contextlib.contextmanager
        def watched() -> Iterator[None]:
            with lock():
                yield
                usable = (
                    copy for copy in self.pool.store.copies() if copy.state in (State.READY, State.LEASED)
                )
                busy.extend(copy for copy in usable if self.pool.store.is_busy(copy.id))

        with mock.patch.object(self.pool.store, "lock", watched):
            self.pool.warm(self.project, self.base)
            self.pool.warm(self.project, self.commit({"app.txt": "two"}))
            self.pool.lease(self.ask("job-1"))
        self.assertEqual(busy, [])

    def test_interrupted_return_is_checked_again(self) -> None:
        for holder, edited in (("clean", False), ("edited", True)):
            tree = self.pool.lease(self.ask(holder)).path
            if edited:
                (tree / "app.txt").write_text("work")
        for copy in self.pool.store.copies():
            self.pool.store.save(replace(copy, state=State.RETURNING))
        done = self.pool.recover()
        self.assertEqual((len(done.removed), len(done.kept)), (1, 1))

    def test_damaged_record_is_kept_and_shown_never_deleted(self) -> None:
        workspace = self.pool.lease(self.ask("job-1"))
        record = workspace.path.parent / "copy.json"
        for damage in ("{", "[]", "{}", '{"state": "flying"}'):
            with self.subTest(damage):
                record.write_text(damage)
                self.pool.recover()
                (copy,) = self.pool.store.copies()
                self.assertEqual(copy.state, State.KEPT)
                self.assertIn("damaged", copy.reason)
        self.assertTrue(workspace.path.exists())

    def test_damaged_template_is_built_again(self) -> None:
        project = replace(self.project, ready=0)
        self.pool.warm(project, self.base)
        (key,) = self.pool.store.templates()
        write_json(self.pool.store.template_folder(key) / "template.json", [])
        self.assertTrue(self.pool.warm(project, self.base).built)

    def test_killed_process_leaves_nothing_that_blocks_the_next(self) -> None:
        script = (
            "import sys, os, signal; from pathlib import Path\n"
            "from astronous.execution.workspaces import *\n"
            "def die(command): os.kill(os.getpid(), getattr(signal, 'SIGKILL', signal.SIGTERM))\n"
            "limits = Limits(99, 1 << 50, 0, 1 << 40)\n"
            "pool = Pool(Path(sys.argv[1]), Settings(limits, 100, 60, {}), Ports(die))\n"
            "project = Project('web-shop', Path(sys.argv[2]), prepare=(('x',),), key_files=('deps.lock',))\n"
            "getattr(pool, sys.argv[4])(*((project, sys.argv[3]) if sys.argv[4] == 'warm'"
            " else (Request(project, sys.argv[3], 'job-1'),)))\n"
        )
        for action in ("warm", "lease"):
            arguments = [
                sys.executable,
                "-c",
                script,
                str(self.home / "pool"),
                str(self.repository),
                self.base,
            ]
            self.assertEqual(subprocess.run([*arguments, action], check=False).returncode, KILLED)
        self.assertEqual(len(self.pool.recover().removed), 2)
        self.assertEqual(self.pool.warm(self.project, self.base).ready, 2)
        self.assertEqual(self.pool.lease(self.ask("job-1")).start, Start.READY)


class LongPaths(PoolCase):
    def test_copy_with_a_path_longer_than_260_characters_is_made_used_returned_and_removed(self) -> None:
        deep = "/".join(["folder-" + "x" * 50] * 4) + "/" + "f" * 60 + ".txt"
        self.base = self.commit({deep: "deep"})
        self.assertEqual(self.pool.warm(self.project, self.base).ready, 2)
        workspace = self.pool.lease(self.ask("job-1"))
        self.assertGreater(len(str(workspace.path / deep)), 260)
        file = long_form(workspace.path / deep)
        self.assertEqual(file.read_text(), "deep")
        file.write_text("changed")
        git(workspace.path, "commit", "--quiet", "--all", "--message=work")
        git(self.repository, "fetch", "--quiet", str(workspace.path), "+HEAD:refs/kept/job-1")
        self.assertEqual(self.pool.release("job-1").kept, "")
        self.assertFalse(workspace.path.exists())
        self.assertEqual(list((self.home / "pool/trash").iterdir()), [])


if __name__ == "__main__":
    unittest.main()

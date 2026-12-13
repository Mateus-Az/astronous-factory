"""Jobs whose project has `workspace`: one prepared tree, many copies, and no work lost when a copy goes back."""

import json
import logging
import threading
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.adapters import Cause
from astronous.execution.workspaces import Pool, Ports, Start, parse_settings, run_command
from astronous.execution.workspaces.model import Copy, State
from astronous.worker.copies import Wanted
from astronous.worker.workspace import Repositories
from tests.unit import test_worker_jobs as jobs
from tests.unit import test_worker_proof as proofs


class PooledCase(jobs.JobCase):
    workspace: dict[str, Any] = {"ready": 0}

    def setUp(self) -> None:
        super().setUp()
        self.configure(self.workspace)
        self.addCleanup(logging.disable, logging.NOTSET)
        logging.disable(logging.WARNING)

    def configure(self, workspace: dict[str, Any], **machine: Any) -> None:
        project = {"repository": str(self.remote), "base": "origin/main", "workspace": workspace}
        self.copies.use({"limits": {"keep_free": "1MB"}, **machine}, {"web-shop": project})

    @property
    def pool(self) -> Pool:
        return Pool(self.root / "pool", parse_settings({}), Ports(run_command))

    def held(self) -> list[Copy]:
        return [copy for copy in self.pool.store.copies() if copy.state is not State.READY]

    def build(self, script: str, **spec: Any) -> Any:
        fields = {"adapter": "agent", "role": "builder", "access": "write", **spec}
        given = {"title": "Add b", "done_when": "b exists", "round": 1}
        workspace = {"branch": "astronous/r-1", "expected_base": self.base}
        workspace |= fields.pop("workspace", {})
        identity = jobs.AgentJobTest.identity
        return self.perform("agent", identity + script, input=given, workspace=workspace, **fields)


class PooledJobTest(PooledCase):
    ready = f"printf %s '{json.dumps(jobs.READY)}' >\"$ASTRONOUS_OUTPUT\""

    def test_all_kinds_of_work_share_one_prepared_tree(self) -> None:
        self.configure(
            {"ready": 0, "prepare": [["sh", "-c", "echo tool >installed"]], "key_files": ["a.txt"]}
        )
        work = "test -e installed && echo b >b.txt; git add .; git commit -qm work; "
        built = self.build(work + self.ready)
        self.assertTrue(built.finished, built.output)
        self.assertEqual(jobs.git(self.remote, "show", "--format=", "--name-only", built.commit), "b.txt")
        place = {"start_commit": built.commit, "expected_base": self.base}
        steps = [{"name": "ok", "command": ["sh", "-c", "test -s b.txt && test -e installed"]}]
        checked = self.perform("command", job="gate", steps=steps, workspace=place)
        self.assertIs(checked.cause, Cause.OK, checked.output)
        members = [{"id": "request/r-1", "commit": built.commit}]
        stacked = self.perform(
            "assemble", steps=steps, members=members, workspace={"branch": "x", "expected_base": self.base}
        )
        self.assertIs(stacked.cause, Cause.OK, stacked.output)
        self.assertEqual(len(self.pool.store.templates()), 1)
        self.assertEqual({copy.start for copy in self.held()}, {Start.COPIED})

    def test_jobs_that_start_together_wait_for_one_tree(self) -> None:
        self.configure({"ready": 0, "prepare": [["sleep", "0.3"]], "key_files": ["a.txt"]})
        repository = self.tools.repositories.get(str(self.remote))

        def take(number: int) -> None:
            folder = self.root / "work" / str(number)
            folder.mkdir(parents=True)
            wanted = Wanted("web-shop", self.base, self.base, folder, folder / "tree")
            self.copies.check_out(wanted, repository, threading.Event().wait)

        threads = [threading.Thread(target=take, args=(number,)) for number in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([copy.start for copy in self.held()], [Start.COPIED] * 4)

    def test_a_session_goes_on_in_its_copy_until_the_request_is_over(self) -> None:
        first = self.build('echo \'{"session":"s-1"}\'; echo "$TMPDIR" >draft; exit 1')
        self.assertEqual(first.session, "s-1")
        second = self.build(
            'test "$TMPDIR" = "$(cat draft)" || exit 7; rm draft resumed; exit 5', session="s-1"
        )
        self.assertEqual(second.exit_code, 5, second.output)
        self.assertEqual(len(self.held()), 1)
        for folder in self.tools.folders.open():
            self.tools.folders.close(folder)
        self.assertEqual(self.tools.folders.remove_of("request/r-1"), 2)
        self.assertEqual(self.held(), [])

    def test_work_that_nobody_committed_stays_and_a_check_leaves_nothing(self) -> None:
        self.build("echo draft >draft; exit 1")
        steps = [{"name": "ok", "command": ["sh", "-c", "echo output >output"]}]
        self.perform("command", job="gate", steps=steps)
        for folder in self.tools.folders.open():
            self.copies.give_back(folder.path)
        (kept,) = self.held()
        self.assertIs(kept.state, State.KEPT)
        self.assertEqual((self.pool.store.tree(kept) / "draft").read_text(), "draft\n")

    def test_copies_of_known_jobs_outlive_their_lease_and_those_of_lost_jobs_do_not(self) -> None:
        self.configure({"ready": 0}, lease="1s")
        self.build("exit 1")
        (held,) = self.held()
        ahead = held.expires_at + 5
        later = Ports(run_command, clock=lambda: ahead)
        with mock.patch("astronous.worker.copies.Ports", return_value=later):
            self.copies.look_after()
            self.assertEqual([copy.id for copy in self.held()], [held.id])
            (record,) = self.root.glob("work/*/copies.json")
            record.unlink()
            ahead += 100
            later = Ports(run_command, clock=lambda: ahead)
        with mock.patch("astronous.worker.copies.Ports", return_value=later):
            self.copies.look_after()
        self.assertEqual(self.held(), [])

    def test_a_base_whose_dependencies_fail_is_told_to_the_agent(self) -> None:
        self.configure({"prepare": [["sh", "-c", "echo no such package; exit 3"]], "key_files": ["a.txt"]})
        outcome = self.build("cat >prompt; git add prompt; git commit -qm work; " + self.ready)
        self.assertIn("no such package", jobs.git(self.remote, "show", f"{outcome.commit}:prompt"))


class PooledProofTest(proofs.SettleReviewTest):
    """Proving a finding needs the commit and its base, also as copies that share their content."""

    def setUp(self) -> None:
        super().setUp()
        project = {"repository": str(self.remote), "base": "origin/main", "workspace": {"ready": 0}}
        self.copies.use({"limits": {"keep_free": "1MB"}}, {"web-shop": project})

    def tearDown(self) -> None:
        self.assertTrue(list((self.root / "pool" / "copies").iterdir()))


class LocalRepositoryTest(jobs.JobCase):
    def test_a_repository_on_this_disk_is_not_stored_twice(self) -> None:
        jobs.git(self.remote, "repack", "-adq")
        copy = Repositories(self.root / "others").get(str(self.remote))
        copy.require([self.base])
        (mine,) = copy.path.glob("objects/pack/*.pack")
        (theirs,) = self.remote.glob("objects/pack/*.pack")
        self.assertTrue(mine.samefile(theirs))
        self.assertNotIn(str(self.remote), (copy.path / "config").read_text())
        new = self.commit("later", {"c.txt": "c"}, self.base)
        copy.require([new])
        self.assertEqual(jobs.git(copy.path, "show", f"{new}:c.txt"), "c")

    def test_a_commit_is_not_used_while_a_fetch_still_writes_its_parents(self) -> None:
        copy = Repositories(self.root / "others").get(str(self.remote))
        copy.require([self.base])
        job = threading.Thread(target=copy.require, args=([self.base],))
        with copy._lock:
            job.start()
            job.join(0.3)
            self.assertTrue(job.is_alive())
        job.join(10)
        self.assertFalse(job.is_alive())

    def test_one_that_borrows_its_objects_is_copied_whole(self) -> None:
        borrower = self.root / "borrower.git"
        jobs.git(self.root, "clone", "-q", "--bare", "--shared", str(self.remote), str(borrower))
        copy = Repositories(self.root / "others").get(str(borrower))
        copy.require([self.base])
        self.assertFalse(Path(copy.path / "objects/info/alternates").exists())

"""An issue goes in and an approved pull request comes out, with the real connector, coordinator and Git."""

import json
import logging
from dataclasses import replace
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.coordinator.code_host import CoordinatorFactory
from astronous.coordinator.service import Coordinator
from astronous.delivery.host import Connector, Report, build_connector, parse_settings
from tests.unit.test_coordinator_flow import deliver, observe_base, observe_merged, only_job, store_shots
from tests.unit.test_coordinator_world import World, commit, make_configuration
from tests.unit.test_host_world import TOKEN, GitHubCase, git

NAME = "web-shop-issue-1"


class CodeHostTest(GitHubCase):
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(logging.disable, logging.NOTSET)
        logging.disable(logging.WARNING)
        self.coordinator = World(self.root, make_configuration(self.root))
        self.addCleanup(self.coordinator.stop)
        self.worker = self.coordinator.join()
        observe_base(self.worker)

    def connector(self) -> Connector:
        settings = parse_settings("web-shop", self.entry(), self.root)
        factory = CoordinatorFactory(self.coordinator.runtime, "web-shop")
        return build_connector(settings, factory, self.root / "connector", {"CODE_TOKEN": TOKEN}, self.clock)

    def cycle(self) -> Report:
        report = self.connector().cycle()
        self.assertEqual(report.problems, [])
        self.coordinator.run()
        return report

    def reach_approval(self) -> str:
        """Take the issue to the question about its batch; return the commit, which only a branch of the worker has."""
        self.world.add_issue(title="cart", body="Add a cart.\n\n## Done when\nit keeps two items\n")
        self.cycle()
        deliver(self, self.coordinator, self.worker, commit(1))
        head = self.commit("the batch")
        git(self.clone, "push", "--quiet", str(self.remote), "HEAD:astronous/batch")
        git(self.clone, "reset", "--quiet", "--hard", "HEAD~1")
        git(self.clone, "reflog", "expire", "--expire=now", "--all")
        git(self.clone, "gc", "--quiet", "--prune=now")
        self.worker.finish(only_job(self, self.coordinator, self.worker), commit=head)
        self.worker.finish(only_job(self, self.coordinator, self.worker))
        self.worker.finish(
            only_job(self, self.coordinator, self.worker), evidence=store_shots(self.coordinator)
        )
        self.coordinator.run()
        return head

    def questions(self) -> list[dict[str, Any]]:
        return list(self.coordinator.ask("GET", "questions")["items"])

    def test_an_issue_becomes_a_request_with_its_own_proof_of_done(self) -> None:
        self.world.add_issue(
            title="cart", body="Add a cart.\n\n## Done when\nit keeps two items\n\n## Notes\nx"
        )
        self.cycle()
        build = only_job(self, self.coordinator, self.worker)
        self.assertEqual(build["spec"]["subject"], f"request/{NAME}")
        self.assertEqual(build["spec"]["input"]["done_when"], "it keeps two items")

    def test_an_approved_pull_request_is_the_approval_of_the_batch(self) -> None:
        head = self.reach_approval()
        self.cycle()
        (pull,) = self.world.pulls()
        self.assertEqual(self.tips()[f"refs/heads/{pull['head']['ref']}"], head)
        self.assertIn(NAME, pull["body"])
        self.assertEqual(len(self.questions()), 1)
        self.world.review(pull["number"], "APPROVED", head)
        self.cycle()
        self.assertEqual(self.questions(), [])
        self.coordinator.reach_disk()
        merge = only_job(self, self.coordinator, self.worker)
        self.assertEqual((merge["spec"]["kind"], merge["spec"]["workspace"]["start_commit"]), ("merge", head))
        self.worker.finish(merge)
        observe_merged(self.worker, merge["spec"]["subject"], head)
        observe_merged(self.worker, f"request/{NAME}", commit(1))
        self.coordinator.run()
        self.assertEqual(self.coordinator.stage(f"request/{NAME}"), "main")
        self.cycle()

    def test_a_login_nobody_listed_decides_nothing(self) -> None:
        head = self.reach_approval()
        self.cycle()
        (pull,) = self.world.pulls()
        self.world.review(pull["number"], "APPROVED", head, login="stranger")
        self.cycle()
        self.assertEqual(len(self.questions()), 1)

    def test_a_closed_issue_cancels_its_request(self) -> None:
        self.world.add_issue(title="cart", body="Add a cart.")
        self.cycle()
        self.world.change(1, state="closed")
        self.cycle()
        self.assertEqual(self.coordinator.stage(f"request/{NAME}"), "cancelled")

    def test_issues_wait_while_the_queue_is_full(self) -> None:
        self.world.add_issue(title="cart", body="Add a cart.")
        active = self.coordinator.runtime.active
        factory = replace(active.configuration.factory, queued_requests=0)
        full = replace(active, configuration=replace(active.configuration, factory=factory))
        with mock.patch.object(self.coordinator.runtime, "active", full):
            self.assertIn("already waiting", self.connector().cycle().problems[0])
        self.clock.now += 120
        self.cycle()
        self.assertEqual(self.coordinator.stage(f"request/{NAME}"), "build")


class RunningTest(GitHubCase):
    def write(self, **changes: Any) -> None:
        (self.root / "home" / "config").mkdir(parents=True)
        token = self.root / "token"
        token.write_text(TOKEN)
        token.chmod(0o600)
        entry = self.entry(token={"file": str(token)}, **changes)
        (self.root / "home/config/host.yaml").write_text(json.dumps({"projects": {"web-shop": entry}}))

    def test_the_coordinator_reads_the_host_by_itself(self) -> None:
        self.world.add_issue(title="cart", body="Add a cart.")
        self.write()
        with Coordinator(make_configuration(self.root), self.root / "home") as coordinator:
            for _ in range(500):
                with coordinator.runtime.store.database.read() as connection:
                    if connection.execute(
                        "SELECT 1 FROM subjects WHERE id = ?", (f"request/{NAME}",)
                    ).fetchone():
                        return
                coordinator.runtime.stopping.wait(0.01)
        self.fail("the issue never became a request")

    def test_a_mistake_in_the_file_is_told_at_the_start(self) -> None:
        self.write(poll="soon")
        with self.assertRaisesRegex(ConfigError, "poll"):
            Coordinator(make_configuration(self.root), self.root / "home").__enter__()

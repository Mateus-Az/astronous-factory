"""The step after a merge: once per batch, at the merged commit, and never in the way of the work."""

import unittest
from dataclasses import replace
from typing import Any

from astronous.config.model import Gate, Step
from astronous.coordinator.api import Role
from tests.unit.test_coordinator_flow import deliver, observe_base, observe_merged, only_job, store_shots
from tests.unit.test_coordinator_world import World, WorldTest, commit, make_configuration

PUBLISH = Gate("publish", (Step("upload", ("upload",)),), 600.0, {"cpu": 1})


class AfterMergeTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        configuration = make_configuration(self.folder)
        self.plain = configuration.projects["web-shop"]
        project = replace(self.plain, gates={**self.plain.gates, "after": "publish"})
        gates = {**configuration.gates, "publish": PUBLISH}
        rules = {**configuration.rules, "merge_train": {"max_lanes": 1}}
        self.world = self.make_world(gates=gates, projects={"web-shop": project}, rules=rules)
        self.worker = self.world.join()
        observe_base(self.worker)
        self.request = self.world.request("cart")

    def reach_approval(self, first: int = 1) -> str:
        deliver(self, self.world, self.worker, commit(first))
        assemble = only_job(self, self.world, self.worker)
        self.worker.finish(assemble, commit=commit(first + 8))
        self.worker.finish(only_job(self, self.world, self.worker))
        shots = only_job(self, self.world, self.worker)
        self.worker.finish(shots, evidence=store_shots(self.world))
        self.world.run()
        return str(assemble["spec"]["subject"])

    def merge(self) -> str:
        batch = self.reach_approval()
        self.answer("approve")
        self.world.run()
        self.world.reach_disk()
        self.worker.finish(only_job(self, self.world, self.worker))
        self.prove(batch)
        return batch

    def prove(self, batch: str) -> None:
        facts = [
            {"key": f"{subject}/git.merged", "value": True, "basis": head}
            for subject, head in ((batch, commit(9)), (self.request, commit(1)))
        ]
        self.worker.sync(facts=facts)

    def answer(self, value: str) -> None:
        (question,) = self.world.ask("GET", "questions")["items"]
        path = f"questions/{question['id'].replace('/', '%2F')}/answer"
        body = {"answer": value, "by": "owner", "basis": question["basis"]}
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", path, body).status, 200)

    def fail_every_try(self) -> None:
        for _ in range(3):
            step = only_job(self, self.world, self.worker)
            self.worker.finish(step, "exit", output={"reason": "the channel refused the build"})
            self.world.run()
            self.world.now += 600
            self.worker.sync()
        self.world.run()

    def restart(self) -> None:
        self.world.stop()
        self.world.start()
        # A worker that stayed alive joins again with what it still holds.
        held = [{"key": job["key"], "token": token} for token, job in self.worker.held.items()]
        self.worker.joined = self.world.join(holding=held).joined

    def steps(self) -> list[dict[str, Any]]:
        return self.world.rows("SELECT * FROM jobs WHERE slot = 'run:after'")

    def test_step_runs_once_at_the_merged_commit_when_the_work_is_already_in_main(self) -> None:
        batch = self.merge()
        step = only_job(self, self.world, self.worker)
        self.assertEqual(self.world.stage(self.request), "main")
        self.assertEqual(step["spec"]["workspace"]["start_commit"], commit(9))
        self.assertEqual(step["spec"]["steps"], [{"name": "upload", "command": ["upload"]}])
        self.worker.finish(step)
        self.world.run()
        self.assertEqual(self.world.stage(batch), "main")
        self.assertEqual(len(self.steps()), 1)

    def test_step_that_keeps_failing_waits_for_a_person_and_the_merge_stands(self) -> None:
        batch = self.merge()
        self.fail_every_try()
        self.assertEqual((self.world.stage(batch), self.world.stage(self.request)), ("unfinished", "main"))
        self.assertEqual(self.world.ask("GET", "status")["questions"], 1)
        (question,) = self.world.ask("GET", "questions")["items"]
        self.assertIn("the channel refused the build", question["text"])
        self.answer("retry")
        self.worker.finish(only_job(self, self.world, self.worker))
        self.world.run()
        self.assertEqual(self.world.stage(batch), "main")

    def test_person_may_go_on_without_the_step(self) -> None:
        batch = self.merge()
        self.fail_every_try()
        self.answer("accept")
        self.world.run()
        self.assertEqual((self.world.stage(batch), len(self.steps())), ("main", 3))

    def test_restart_of_the_coordinator_neither_loses_nor_repeats_the_step(self) -> None:
        batch = self.merge()
        self.restart()
        step = only_job(self, self.world, self.worker)
        self.restart()
        self.assertEqual(self.worker.finish(step)["accepted"], [step["key"]])
        self.restart()
        self.world.run()
        self.assertEqual((self.world.stage(batch), len(self.steps())), ("main", 1))
        self.assertEqual(self.worker.claim(), [])

    def test_merge_seen_while_the_batch_waits_for_a_person_still_gets_its_step(self) -> None:
        batch = self.reach_approval()
        self.world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE subjects SET stage = 'escalated', entry = entry + 1 WHERE id = ?", (batch,)
            )
        )
        self.prove(batch)
        self.assertEqual(only_job(self, self.world, self.worker)["spec"]["job"], "after")

    def test_next_batch_does_not_wait_for_the_step(self) -> None:
        self.merge()
        only_job(self, self.world, self.worker)
        observe_base(self.worker, commit(9))
        self.world.request("checkout")
        deliver(self, self.world, self.worker, commit(2))
        self.assertEqual(only_job(self, self.world, self.worker)["spec"]["kind"], "assemble")

    def test_batch_ends_when_the_project_no_longer_names_the_step(self) -> None:
        batch = self.merge()
        self.world.run()
        self.world.configuration = replace(self.world.configuration, projects={"web-shop": self.plain})
        self.worker.claim()
        self.restart()
        self.world.run()
        self.worker.finish(next(iter(self.worker.held.values())), "stopped")
        self.world.run()
        self.assertEqual(self.world.stage(batch), "main")


class WithoutStepTest(WorldTest):
    def test_project_without_the_step_ends_its_batch_at_the_merge(self) -> None:
        world: World = self.make_world()
        worker = world.join()
        observe_base(worker)
        request = world.request("cart")
        deliver(self, world, worker, commit(1))
        assemble = only_job(self, world, worker)
        worker.finish(assemble, commit=commit(9))
        worker.finish(only_job(self, world, worker))
        worker.finish(only_job(self, world, worker), evidence=store_shots(world))
        world.run()
        observe_merged(worker, assemble["spec"]["subject"], commit(9))
        observe_merged(worker, request, commit(1))
        world.run()
        self.assertEqual(world.stage(assemble["spec"]["subject"]), "main")


if __name__ == "__main__":
    unittest.main()

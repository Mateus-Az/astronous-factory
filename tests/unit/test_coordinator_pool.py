"""A gate with a pool: the first machine with a free slot takes the job, and one that is away costs no try."""

from dataclasses import replace
from typing import Any

from astronous.cli import render
from astronous.config.model import PoolMachine, Step
from tests.unit.test_coordinator_flow import observe_base
from tests.unit.test_coordinator_world import Worker, World, WorldTest, commit, make_configuration

AWAY: dict[str, Any] = {
    "output": {"reason": "gpu-a does not answer", "pool_machine_away": True},
    "not_before_s": 300.0,
}


class PoolTest(WorldTest):
    def open(self, *pool: PoolMachine) -> tuple[World, Worker]:
        configuration = make_configuration(self.folder)
        steps = (Step("check", ("remote-check", "--on={machine}")),)
        gate = replace(configuration.gates["fast"], steps=steps, unavailable=(75,), pool=pool)
        world = self.make_world(gates={**configuration.gates, "fast": gate})
        worker = world.join()
        observe_base(worker)
        return world, worker

    def deliver(self, world: World, worker: Worker, *names: str) -> list[dict[str, Any]]:
        """Bring requests to their gate and return the jobs that their gates got."""
        found = []
        for number, name in enumerate(names, start=len(world.rows("SELECT 1 FROM subjects")) + 1):
            world.request(name)
            world.run()
            (job,) = [job for job in worker.claim() if job["spec"]["job"] == "builder"]
            worker.finish(job, commit=commit(number), output={"status": "delivered"})
            found += self.gates(world, worker)
        return found

    def gates(self, world: World, worker: Worker) -> list[dict[str, Any]]:
        world.run()
        return [job for job in worker.claim() if job["spec"]["job"] == "gate"]

    def machines(self, jobs: list[dict[str, Any]]) -> list[str]:
        return [job["spec"]["pool_machine"] for job in jobs]

    def pool(self, world: World) -> dict[str, dict[str, Any]]:
        return {item["id"]: item for item in world.ask("GET", "status")["pool_machines"]}

    def test_first_machine_with_a_free_slot_is_named_to_the_command(self) -> None:
        world, worker = self.open(PoolMachine("gpu-b", 1), PoolMachine("gpu-a", 1))
        (job,) = self.deliver(world, worker, "one")
        self.assertEqual(job["spec"]["pool_machine"], "gpu-b")
        self.assertEqual(job["spec"]["steps"][0]["command"], ["remote-check", "--on=gpu-b"])
        self.assertEqual(job["spec"]["uses"], {"cpu": 1})

    def test_full_machine_sends_the_job_to_the_next_and_a_freed_slot_is_used(self) -> None:
        world, worker = self.open(PoolMachine("gpu-a", 2), PoolMachine("gpu-b", 1))
        jobs = self.deliver(world, worker, "one", "two", "three", "four")
        self.assertEqual(self.machines(jobs), ["gpu-a", "gpu-a", "gpu-b"])
        # The fourth has no job at all: no command runs for it, so nothing is connected to a machine.
        query = "SELECT slot FROM jobs WHERE subject = 'request/four' AND slot LIKE 'run:%'"
        self.assertEqual((world.stage("request/four"), world.rows(query)), ("gate", []))
        found = self.pool(world)["gpu-a"]
        self.assertEqual((found["used"], found["slots"], found["reason"]), (2, 2, "every slot is in use"))
        worker.finish(jobs[0])
        self.assertEqual(self.machines(self.gates(world, worker)), ["gpu-a"])

    def test_missing_machine_is_left_without_counting_tries_and_asked_again_later(self) -> None:
        world, worker = self.open(PoolMachine("gpu-a", 1), PoolMachine("gpu-b", 1))
        (job,) = self.deliver(world, worker, "one")
        worker.finish(job, "launch", **AWAY)
        (job,) = self.gates(world, worker)
        self.assertEqual(job["spec"]["pool_machine"], "gpu-b")
        found = self.pool(world)["gpu-a"]
        self.assertEqual((found["used"], found["reason"]), (0, "gpu-a does not answer"))
        shown = render.overview(world.ask("GET", "status"), world.now)
        self.assertRegex(shown, r"gpu-a +0 of 1 +gpu-a does not answer \(asked again in 5m\)")
        self.assertRegex(shown, r"gpu-b +1 of 1 +every slot is in use")
        worker.finish(job)
        # Another request does not have to find out by itself.
        (job,) = self.deliver(world, worker, "two")
        self.assertEqual(job["spec"]["pool_machine"], "gpu-b")
        world.now += 301.0
        worker.sync()
        (job,) = self.deliver(world, worker, "three")
        self.assertEqual(job["spec"]["pool_machine"], "gpu-a")
        self.assertIsNone(self.pool(world)["gpu-a"]["away_until"])

    def test_pool_that_is_away_as_a_whole_never_runs_out_of_tries(self) -> None:
        world, worker = self.open(PoolMachine("gpu-a", 1))
        jobs = self.deliver(world, worker, "one")
        for _ in range(5):
            self.assertEqual(self.machines(jobs), ["gpu-a"])
            worker.finish(jobs[0], "launch", **AWAY)
            self.assertEqual(self.gates(world, worker), [])
            world.now += 301.0
            worker.sync()
            jobs = self.gates(world, worker)
        self.assertEqual(world.stage("request/one"), "gate")
        self.assertEqual(world.ask("GET", "questions")["items"], [])

    def test_job_that_gives_no_answer_for_another_reason_leaves_the_machine_open(self) -> None:
        world, worker = self.open(PoolMachine("gpu-a", 1))
        (job,) = self.deliver(world, worker, "one")
        worker.finish(job, "launch", not_before_s=300.0, output={"reason": "no room for a copy here"})
        self.assertEqual(self.pool(world)["gpu-a"]["reason"], "")

    def test_full_machine_is_waited_for_before_a_slower_one_is_used(self) -> None:
        world, worker = self.open(PoolMachine("gpu-a", 1, 120.0), PoolMachine("gpu-b", 1))
        jobs = self.deliver(world, worker, "one", "two")
        self.assertEqual(self.machines(jobs), ["gpu-a"])
        world.now += 119.0
        worker.sync()
        self.assertEqual(self.gates(world, worker), [])
        world.now += 1.0
        worker.sync()
        self.assertEqual(self.machines(self.gates(world, worker)), ["gpu-b"])

    def place_of_the_one_that_waits(self, cause: str, **ending: Any) -> str:
        world, worker = self.open(PoolMachine("gpu-a", 1, 3600.0), PoolMachine("gpu-b", 2))
        (job,) = self.deliver(world, worker, "one", "two")
        worker.finish(job, cause, **ending)
        found = {job["spec"]["subject"]: job["spec"] for job in self.gates(world, worker)}
        return str(found["request/two"]["pool_machine"])

    def test_wait_ends_when_the_better_machine_has_a_free_slot(self) -> None:
        self.assertEqual(self.place_of_the_one_that_waits("ok"), "gpu-a")

    def test_nobody_waits_for_a_machine_that_is_away(self) -> None:
        self.assertEqual(self.place_of_the_one_that_waits("launch", **AWAY), "gpu-b")

    def test_slots_survive_a_restart_of_the_coordinator(self) -> None:
        world, worker = self.open(PoolMachine("gpu-a", 1), PoolMachine("gpu-b", 1))
        (job,) = self.deliver(world, worker, "one")
        worker.finish(job, "launch", **AWAY)
        self.assertEqual(self.machines(self.gates(world, worker)), ["gpu-b"])
        world.stop()
        world.start()
        found = self.pool(world)
        self.assertEqual((found["gpu-a"]["reason"], found["gpu-b"]["used"]), ("gpu-a does not answer", 1))

    def test_gate_without_a_pool_is_as_before(self) -> None:
        world, worker = self.open()
        (job,) = self.deliver(world, worker, "one")
        self.assertNotIn("pool_machine", job["spec"])
        self.assertEqual(self.pool(world), {})
        self.assertNotIn("pool machine", render.overview(world.ask("GET", "status"), world.now))

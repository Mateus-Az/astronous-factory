"""What the settings of a gate and of the optional checks become in the jobs and the watch of a machine."""

import unittest
from dataclasses import replace
from typing import Any

from astronous.coordinator.specs import find_gate
from tests.unit.test_coordinator_flow import commit, observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest, complete_stages

CHECKS: dict[str, Any] = {"precheck": {"areas": {"enforced": True}}, "visual_check": {"captures": "shots"}}


class SpecTest(WorldTest):
    def specs(self, **rules: Any) -> dict[str, dict[str, Any]]:
        """Return the specification of every command job on the way to the approval, by the name of the job."""
        world = self.make_world(rules={"state": {"stages": complete_stages()}, **rules})
        gates = world.configuration.gates
        for job in ("gate", "evidence"):
            gate = find_gate(world.configuration, world.configuration.projects["web-shop"], job)
            assert gate
            gates[gate.name] = replace(gate, unavailable=(75,), ran="ran.txt" if rules else "")  # type: ignore[index]
        worker, found = world.join(), {}
        observe_base(worker)
        world.request("cart")
        worker.finish(only_job(self, world, worker), commit=commit(1), output={"status": "delivered"})
        for head in ("", "", commit(9), "", ""):
            job = only_job(self, world, worker)
            found[job["spec"]["job"]] = job["spec"]
            if job["spec"]["job"] != "evidence":
                worker.finish(job, commit=head, output={"verdict": "approve"})
        self.watched = worker.sync()["watch"][0]
        return found

    def test_declared_checks_reach_the_jobs_they_are_for(self) -> None:
        specs = self.specs(**CHECKS, collision={})
        self.assertEqual(specs["gate"]["unavailable"], [75])
        self.assertEqual(specs["gate"]["precheck"], CHECKS["precheck"])
        self.assertEqual(specs["evidence"]["visual_check"], CHECKS["visual_check"])
        self.assertNotIn("precheck", specs["tests"])
        self.assertEqual(specs["gate"]["ran"], "ran.txt")
        self.assertEqual(self.watched["collision"], {})

    def test_checks_nobody_declared_reach_no_job(self) -> None:
        specs = self.specs()
        self.assertNotIn("precheck", specs["gate"])
        self.assertNotIn("ran", specs["gate"])
        self.assertNotIn("visual_check", specs["evidence"])
        self.assertIsNone(self.watched["collision"])


if __name__ == "__main__":
    unittest.main()

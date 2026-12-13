"""A request that comes back is built again with what the policy declares as stronger."""

import unittest
from typing import Any

from astronous.config.model import Adapter, Provider
from astronous.coordinator.orders import describe_command
from tests.unit.test_coordinator_flow import commit, observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest, complete_stages

START = ["agent-cli", "--model", "{model}", "--effort", "{effort}"]


class EscalationTest(WorldTest):
    def rounds(self, resume: list[str], **policy: Any) -> list[dict[str, Any]]:
        """Return the specification of the builder in each round of a request that never passes its gate."""
        settings = {"start": START, "resume": resume, "session": {"field": "id"}, "events": "json_lines"}
        self.world = self.make_world(
            adapters={"events": Adapter("events", settings)},
            providers={"provider-a": Provider("provider-a", "events", ("model-small", "model-large"), 30)},
            rules={"state": {"stages": complete_stages()}, "model_policy": policy},
        )
        worker, found = self.world.join(), []
        observe_base(worker)
        self.world.request("cart", risk="low")
        for number in range(1, 4):
            self.world.now += 1
            build = only_job(self, self.world, worker)
            found.append(build["spec"])
            worker.finish(
                build, commit=commit(number), output={"status": "delivered"}, session=f"talk-{number}"
            )
            worker.finish(only_job(self, self.world, worker), "exit", output={"reason": "a test fails"})
        return found

    def test_each_failed_round_makes_the_next_builder_stronger(self) -> None:
        found = self.rounds(
            ["agent-cli", "--resume", "{session}", "--model", "{model}", "--effort", "{effort}"]
        )
        self.assertEqual(
            [(spec["model"], spec["effort"]) for spec in found],
            [("model-small", "medium"), ("model-small", "high"), ("model-large", "high")],
        )
        self.assertEqual([spec["session"] for spec in found], ["", "talk-1", "talk-2"])
        told = " ".join(item["outcome"] for item in self.world.ask("GET", "requests/cart/explain")["items"])
        self.assertIn("model-large at high effort, after model-small at high", told)
        self.assertIn(
            "policy decided provider-a model-large at high (escalation); "
            "the command of provider-a receives model model-large, effort high",
            told,
        )

    def test_what_a_resumed_conversation_receives_is_read_from_resume(self) -> None:
        found = self.rounds(
            ["agent-cli", "--resume", "{session}", "--model", "{model}", "--effort", "medium"]
        )
        self.assertEqual(found[2]["session"], "talk-2")
        items = self.world.ask("GET", "requests/cart/explain")["items"]
        told = [item["outcome"] for item in items if "policy decided" in item["outcome"]]
        self.assertTrue(
            told[2].endswith(
                "the command of provider-a receives model model-large, no effort (resume), or model "
                "model-large, effort high if the machine has to start a new conversation"
            ),
            told[2],
        )

    def test_conversation_that_cannot_change_its_model_is_left_behind(self) -> None:
        found = self.rounds(["agent-cli", "--resume", "{session}"])
        self.assertEqual([spec["session"] for spec in found], ["", "", ""])
        self.assertIn("a test fails", str(found[1]["input"]["findings"]))

    def test_policy_decides_after_how_many_failed_rounds(self) -> None:
        found = self.rounds(["agent-cli", "--resume", "{session}"], escalate_after=2)
        self.assertEqual([spec["effort"] for spec in found], ["medium", "medium", "high"])
        self.assertEqual([spec["session"] for spec in found], ["", "talk-1", ""])


class DescribeCommandTest(unittest.TestCase):
    def test_value_given_through_the_environment_is_received(self) -> None:
        adapter = Adapter("events", {"start": ["agent-cli"], "environment": {"EFFORT": "{effort}"}})
        spec = {"provider": "provider-a", "model": "model-small", "effort": "high", "session": ""}
        told = describe_command({"policy": "it"}, spec, adapter)
        self.assertTrue(told.endswith("receives no model, effort high"), told)


if __name__ == "__main__":
    unittest.main()

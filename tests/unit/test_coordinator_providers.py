"""A rule that names several providers: the factory moves between them and nowhere else."""

import unittest
from typing import Any

from astronous.config.model import Account, Provider
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import World, WorldTest, complete_stages

FORCE = {"providers": ["provider-a", "provider-b"], "model": "model-large", "effort": "high"}


class ProviderListTest(WorldTest):
    def world_with(self, closed: tuple[str, ...], **rule: Any) -> World:
        providers = {
            "provider-a": ("model-large",),
            "provider-b": ("model-large",),
            "provider-c": ("model-small",),
        }
        rules = {"required": [{"id": "hard-work", "force": FORCE, **rule}]}
        return self.make_world(
            providers={name: Provider(name, "events", models, 30) for name, models in providers.items()},
            accounts={
                f"account-{name[-1]}": Account(
                    f"account-{name[-1]}", name, "~/.agent", ("machine-a",), 30, name not in closed
                )
                for name in providers
            },
            rules={"state": {"stages": complete_stages()}, "model_policy": rules},
        )

    def build(self, world: World) -> dict[str, Any]:
        worker = world.join()
        observe_base(worker)
        world.request("cart")
        return dict(only_job(self, world, worker)["spec"])

    def test_second_listed_provider_takes_the_same_model_and_effort(self) -> None:
        spec = self.build(self.world_with(("provider-a",), fallback="none"))
        self.assertEqual(
            (spec["provider"], spec["model"], spec["effort"]), ("provider-b", "model-large", "high")
        )

    def test_work_waits_and_status_names_the_rule(self) -> None:
        world = self.world_with(("provider-a", "provider-b"), fallback="none")
        worker = world.join()
        observe_base(worker)
        world.request("cart")
        world.run()
        self.assertEqual(worker.claim(), [])
        self.assertIn("rule hard-work allows only", world.ask("GET", "status")["oldest_wait"]["reason"])

    def test_named_fallback_takes_over_after_the_listed_providers(self) -> None:
        spec = self.build(self.world_with(("provider-a", "provider-b"), fallback=["provider-c"]))
        self.assertEqual(
            (spec["provider"], spec["model"], spec["effort"]), ("provider-c", "model-small", "high")
        )


if __name__ == "__main__":
    unittest.main()

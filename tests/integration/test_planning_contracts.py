"""What the decomposer writes, read by the modules that come after it: state, context pack, roles and messaging."""

import unittest
from pathlib import Path

from astronous.engine.state.queue import Situation
from astronous.engine.state.tracker import NewRequest
from astronous.engine.state.transitions import Order
from astronous.knowledge.messaging import Draft, MessageStore, Messenger
from astronous.knowledge.messaging import load_settings as load_messaging
from astronous.planning.context_pack.service import PackRequest
from astronous.planning.context_pack.settings import build_settings as build_pack_settings
from astronous.planning.decomposer.model import Decision, QueueTask
from astronous.planning.decomposer.planner import decompose
from astronous.planning.decomposer.request import parse_request
from astronous.planning.decomposer.resume import draft_continuation
from astronous.planning.decomposer.settings import build_settings
from astronous.planning.decomposer.store import save_decision
from astronous.quality.merge_train.settings import parse_settings as parse_train_settings
from astronous.quality.roles import PromptRequest, assemble, load_config, load_texts
from astronous.quality.roles.vocabulary import RISKS
from astronous.routing.model_policy.policy import BUNDLED_POLICY, load_policy
from tests.integration.world import FactoryCase, git

REQUEST = """
request: Customers see what they will pay
slices:
  - key: total
    title: Cart total
    text: Add total(prices) to shop/cart.py.
    areas: [shop/cart.py]
    criteria: [a test proves that total adds the shipping]
    estimate_minutes: 20
    risk: low
    surfaces: [api]
  - key: coupon
    title: Cart coupon
    text: Subtract the coupon in shop/coupon.
    areas: [shop/coupon]
    after: [total]
    criteria: [a test proves that a coupon lowers the total]
    estimate_minutes: 20
    risk: high
    surfaces: [api]
"""
DELIVERY = """# Cart total

## Files
shop/cart.py: total(prices) adds the shipping

## Not verified
Prices in another currency

## Remaining
- Show the total in the page footer
"""


class PlanningCase(FactoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_project()
        self.settings = build_settings(environ={"ASTRONOUS_HOME": str(self.home)})

    def decide(self, text: str = REQUEST, queue: tuple[QueueTask, ...] = ()) -> Decision:
        decision = decompose(parse_request(text), queue, self.settings, self.clock())
        self.assertEqual(decision.errors, ())
        return decision

    def save_plan(self) -> Path:
        return save_decision(self.decide(), self.settings)


class DecomposerToStateTest(PlanningCase):
    def test_blocked_slice_waits_until_git_proves_its_blocker_is_merged(self) -> None:
        tracker = self.open_tracker()
        for task in self.decide().tasks:
            tracker.create(NewRequest(task.id, task.title, depends_on=task.after))
        self.assertEqual(self.situations(), {"cart-total": Situation.READY, "cart-coupon": Situation.BLOCKED})

        tracker.move("cart-total", Order("build"))
        commit = self.deliver_branch("cart-total", {"shop/total.py": "TOTAL = 1\n"})
        tracker.move("cart-total", Order("gate"))
        git(self.code, "push", "-q", "origin", f"{commit}:main")
        self.assertEqual(self.situations(), {"cart-coupon": Situation.READY})

    def situations(self) -> dict[str, Situation]:
        items, problems = self.open_tracker().queue()
        self.assertEqual(problems, [])
        return {item.id: item.situation for item in items}

    def test_slice_waits_for_a_request_in_the_build_stage(self) -> None:
        """`active_states` of decomposer names stages of engine.state."""
        request = self.bring_to(self.open_tracker(), "cart-total", "build")
        queue = (QueueTask(request.id, ("shop/coupon",), state=request.stage),)
        waiting = self.decide(REQUEST.replace("title: Cart total", "title: Cart sum"), queue)
        self.assertEqual(waiting.tasks[1].waits_for, ("cart-total",))

    def test_request_that_is_being_built_cannot_be_split(self) -> None:
        """`locked_states` of decomposer names stages of engine.state."""
        request = self.bring_to(self.open_tracker(), "shop-page", "build")
        queue = (QueueTask(request.id, state=request.stage),)
        decision = decompose(
            parse_request(f"{REQUEST}\nparent: shop-page"), queue, self.settings, self.clock()
        )
        self.assertEqual(decision.outcome, "refused")


class DecomposerToContextPackTest(PlanningCase):
    def test_saved_plan_is_a_tasks_file_for_the_pack(self) -> None:
        plan = self.save_plan()
        self.open_worktree("cart-total")
        _, text = self.write_pack(PackRequest("cart-total"), tasks_file=str(plan))
        for expected in ("# Cart total", "areas: shop/cart.py", "risk low", "adds the shipping"):
            self.assertIn(expected, text)

    def test_dependent_slice_receives_the_delivery_of_its_blocker(self) -> None:
        """Both modules call the blockers of a task `after`."""
        plan = self.save_plan()
        self.open_worktree("cart-coupon")
        delivery = self.home / "notes" / "cart-total" / "DELIVERY.md"
        delivery.parent.mkdir(parents=True)
        delivery.write_text(DELIVERY, encoding="utf-8")
        _, text = self.write_pack(PackRequest("cart-coupon"), tasks_file=str(plan))
        self.assertIn("predecessor cart-total", text)

    def test_criteria_enter_the_pack_once(self) -> None:
        """decomposer ends `text` with the criteria; context_pack adds only those the text does not say."""
        plan = self.save_plan()
        self.open_worktree("cart-total")
        _, text = self.write_pack(PackRequest("cart-total"), tasks_file=str(plan))
        self.assertEqual(text.count("a test proves that total adds the shipping"), 1)

    def test_request_in_the_build_stage_is_a_neighbor(self) -> None:
        """`active_states` of context_pack names stages of engine.state."""
        request = self.bring_to(self.open_tracker(), "cart-total", "build")
        self.assertIn(request.stage, build_pack_settings().active_states)

    def test_rest_of_a_delivery_becomes_a_draft_with_the_same_areas(self) -> None:
        task = QueueTask("cart-total", ("shop/cart.py",))
        draft = draft_continuation(task, DELIVERY, {"cart-total"}, self.settings)
        self.assertEqual([item["id"] for item in draft["slices"]], ["cart-total-c1"])
        for section in ("Files", "Not verified", "Remaining"):
            self.assertIn(section, build_pack_settings().delivery_sections)
            self.assertIn(f"## {section}\n", DELIVERY)


class DecomposerToRolesTest(PlanningCase):
    def prompt(self, role: str, diff: str = "") -> tuple[str, tuple[str, ...]]:
        task = self.decide().tasks[1]
        config = load_config()
        request = PromptRequest(
            role,
            1,
            task.risk,
            task.id,
            task.title,
            criteria=task.criteria,
            scope_areas=task.areas,
            diff_text=diff,
        )
        result = assemble(config, request, load_texts(config.role(role), config), lambda: "nonce")
        return result.prompt, result.warnings

    def test_criteria_and_risk_of_a_slice_fit_the_builder_prompt(self) -> None:
        prompt, warnings = self.prompt("builder")
        self.assertEqual(warnings, ())
        self.assertIn("a test proves that a coupon lowers the total", prompt)
        self.assertIn("risk: high", prompt)

    def test_file_below_an_area_is_in_scope_for_the_reviewer(self) -> None:
        """An area such as `shop/coupon` covers everything below it, in both modules."""
        _, warnings = self.prompt(
            "code", "diff --git a/shop/coupon/rate.py b/shop/coupon/rate.py\n+RATE = 1\n"
        )
        self.assertEqual(warnings, ())

    def test_builder_is_told_the_sections_that_other_modules_read(self) -> None:
        """decomposer and context_pack look for these headings in the delivery note."""
        prompt, _ = self.prompt("builder")
        self.assertIn("## Remaining", prompt)


class SharedWordsTest(PlanningCase):
    def test_every_module_uses_the_same_risk_levels(self) -> None:
        train = parse_train_settings({"repository": str(self.code)}, self.home)
        self.assertEqual(self.settings.risk_levels, RISKS)
        self.assertEqual(self.settings.risk_levels, load_policy(BUNDLED_POLICY).risk_levels)
        self.assertEqual(set(self.settings.risk_levels) - set(train.standard_risks), {"high"})

    def test_generated_id_names_a_request_a_branch_and_an_inbox(self) -> None:
        text = REQUEST.replace("title: Cart total", f"title: {'Very long title ' * 8}")
        task = self.decide(text).tasks[0]
        request = self.open_tracker().create(NewRequest(task.id))
        git(self.code, "check-ref-format", "--branch", request.branch.name)
        self.assertEqual(self.send(task.id), task.id)

    def test_given_id_of_any_length_can_receive_a_message(self) -> None:
        """A request that can be created can be told something."""
        text = REQUEST.replace("title: Cart total", f"title: Cart total\n    id: {'a' * 65}")
        task = self.decide(text).tasks[0]
        self.open_tracker().create(NewRequest(task.id))
        self.assertEqual(self.send(task.id), task.id)

    def send(self, recipient: str) -> str:
        messenger = Messenger(MessageStore(self.home / "messaging"), load_messaging(), self.clock)
        return messenger.send(Draft(recipient, "coordinator", "Rebase now.")).message.recipient


if __name__ == "__main__":
    unittest.main()

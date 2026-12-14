"""What state, batches, usage, logs and reservations leave on disk, read by the modules that measure and clean."""

import io
import json
import unittest
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

from astronous.common.files import write_json
from astronous.engine.state.settings import parse_settings as parse_state_settings
from astronous.observability import metrics
from astronous.observability.output_digest import Request as DigestRequest
from astronous.observability.output_digest import Runtime, digest
from astronous.observability.output_digest import load_settings as load_digest
from astronous.quality.merge_train import Candidate
from astronous.quality.roles import load_config as load_roles
from astronous.routing import model_policy, usage
from astronous.routing.machines import MachineRouter, ReservationRequest
from astronous.routing.machines.settings import parse_catalog
from astronous.routing.model_policy.policy import BUNDLED_POLICY
from astronous.safety.cleanup.config import load_config as load_cleanup
from astronous.safety.cleanup.reservations import load_reservations
from astronous.safety.loop_guard import Event, LoopGuard, StateStore, Verdict
from astronous.safety.loop_guard import load_config as load_guard
from tests.integration.world import NOW, FactoryCase

HOUR = 3600.0
USAGE = """
sources:
  - provider: provider-a
    root: {root}
    glob: "*.jsonl"
    account: {{pattern: "^([^.]+)", default: account-a}}
    task: {{field: folder, pattern: "([^/]+)$"}}
    records:
      where: {{kind: reply}}
      time: at
      id: id
      fields: {{model: model, effort: effort, folder: folder, input: input, output: output}}
"""


class StateToMetricsTest(FactoryCase):
    """One request walks the whole default flow and lands."""

    def setUp(self) -> None:
        super().setUp()
        self.open_project()
        commit = self.deliver_branch("cart-total", {"shop/total.py": "TOTAL = 1\n"})
        tracker = self.open_tracker()
        self.bring_to(tracker, "cart-total", "approval")
        train = self.open_train([Candidate("cart-total", commit, "low")])
        train.assemble()
        train.approve(1, by="owner")
        self.clock.advance(60)
        tracker.reconcile()

    def load(self, **options: Any) -> metrics.Records:
        write_json(self.home / "metrics.yaml", options)
        settings = metrics.load_settings(self.home / "metrics.yaml")
        return metrics.load_records(self.home, settings)

    def test_every_stay_of_a_request_is_measured(self) -> None:
        """metrics reads the moves of engine.state as stays."""
        records = self.load(items_glob="state/requests/*/*.json")
        (item,) = records.items
        self.assertEqual((item.id, records.discarded), ("cart-total", 0))
        self.assertIn("build", [stay.stage for stay in item.transitions])

    def test_default_stages_are_those_of_the_request_state(self) -> None:
        """metrics names its stages after those of engine.state."""
        state, measured = parse_state_settings({}), metrics.load_settings()
        self.assertEqual(measured.done_stage, state.roles.done)
        self.assertLessEqual(set(state.stages) - set(state.roles.terminal), set(measured.stages))

    def test_landed_batch_is_measured(self) -> None:
        """metrics reads the closed batches as merge_train stores them."""
        (batch,) = self.load(batches_glob="merge_train/closed/*.json").batches
        self.assertEqual(batch.item_ids, ("cart-total",))
        self.assertIsNotNone(batch.time)


class UsageToModelPolicyTest(FactoryCase):
    def usage(self, *arguments: str) -> dict[str, Any]:
        config, out = self.home / "usage.yaml", io.StringIO()
        config.write_text(USAGE.format(root=self.home / "logs"), encoding="utf-8")
        code = usage.main(["--config", str(config), *arguments], clock=self.clock, out=out)
        self.assertEqual(code, 0, out.getvalue())
        return dict(json.loads(out.getvalue()))

    def write_log(self, account: str, replies: Iterable[dict[str, Any]]) -> None:
        path = self.home / "logs" / f"{account}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(reply) + "\n" for reply in replies), encoding="utf-8")

    def read_quota(self, **used: float) -> None:
        """Record two readings per account, one hour apart, the last one now."""
        readings = [
            {"read_at": at, "provider": "provider-a", "account": account, "window": "long"}
            | {"used_pct": percent - back, "resets_at": NOW + 48 * HOUR, "source": "test"}
            for account, percent in used.items()
            for at, back in ((NOW - HOUR, 1.0), (NOW, 0.0))
        ]
        self.home.mkdir(parents=True, exist_ok=True)
        write_json(self.home / "readings.json", {"readings": readings})
        self.usage("record", "--input", str(self.home / "readings.json"))

    def test_forecast_tells_the_policy_which_account_is_exhausted(self) -> None:
        """model_policy reads the `forecast.json` of usage."""
        self.read_quota(account_a=100.0, account_b=40.0)
        statuses = {item["account"]: item["status"] for item in self.usage("forecast")["accounts"]}
        self.assertEqual(statuses["account_a"], "exhausted")
        availability = model_policy.load_availability(self.home / "usage" / "forecast.json")
        self.assertEqual([item.available for item in availability["provider-a"]], [False, True])

    def test_run_without_an_effort_keeps_the_history_readable(self) -> None:
        """usage has no effort when the log says none; one such run must not make the history unreadable."""
        reply = {
            "kind": "reply",
            "at": NOW - 60,
            "id": "r1",
            "model": "model-a",
            "folder": "/work/cart-total",
        }
        self.write_log("account-a", [{**reply, "input": 100, "output": 20}])
        self.usage("collect")
        (run,) = usage.store.UsageStore(self.home / "usage").load_runs()
        self.assertEqual((run.task, run.account, run.tokens.total), ("cart-total", "account-a", 120))
        history = self.home / "history.jsonl"
        outcome = model_policy.Outcome(
            "web",
            "builder",
            run.provider,
            run.model,
            run.effort,
            True,
            run.task,
            run.minutes,
            run.tokens.total,
        )
        model_policy.append_outcome(history, outcome)
        self.assertEqual(len(model_policy.read_history(history)), 1)


class RolesToModelPolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = model_policy.load_policy(BUNDLED_POLICY)

    def test_builder_has_its_own_defaults(self) -> None:
        self.assertIn(load_roles().role("builder").name, self.policy.defaults)

    def test_reviewer_of_a_large_diff_gets_the_strongest_model(self) -> None:
        """model_policy names the reviewer as roles does: `code`."""
        role = load_roles().role("code").name
        diff = model_policy.DiffSummary(lines=2000, files=30)
        decision = model_policy.choose(model_policy.Request("web", role, "low", diff=diff), self.policy, ())
        self.assertEqual(decision.model, self.policy.model_ladder[-1])


class OutputDigestToLoopGuardTest(FactoryCase):
    """An agent runs the same failing build until the guard has to speak."""

    OUTPUT = "".join(f"step {n} ok\n" for n in range(400)) + "error: no such symbol `total`\n"

    def repeat(self, show: Callable[[int], str]) -> Verdict:
        guard = LoopGuard(StateStore(self.home / "loop_guard", self.clock), load_guard(), self.clock)
        agent = Event("cart-total", "s1", tool="shell", arguments={"command": "make all"}, exit_code=1)
        for attempt in range(5):
            self.clock.advance(90)
            guard.record(replace(agent, result=show(attempt)))
        return guard.check(agent)

    def test_whole_output_shows_the_loop(self) -> None:
        self.assertTrue(self.repeat(lambda attempt: self.OUTPUT).in_loop)

    def test_digest_of_the_same_output_shows_the_same_loop(self) -> None:
        """What output_digest adds to a repeated output, such as its count, is noise to loop_guard."""

        def shorten(attempt: int) -> str:
            runtime = Runtime({"ASTRONOUS_HOME": str(self.home)}, self.clock, pid=4000 + 7 * attempt)
            request = DigestRequest(exit_code=1, label="build", scope="cart-total")
            return digest(self.OUTPUT, request, load_digest({}), runtime).text

        self.assertTrue(self.repeat(shorten).in_loop)


class ToCleanupTest(FactoryCase):
    def test_reservation_of_a_machine_slot_is_the_trail_cleanup_follows(self) -> None:
        catalog = parse_catalog(
            {"machines": [{"id": "machine-a", "host": "machine-a", "cpu_slots": 1, "work": ["build"]}]},
            "test",
        )
        router = MachineRouter(self.home / "machines", catalog, self.clock)
        given = router.reserve(ReservationRequest("machine-a", "build", "cart-total", 4321, NOW - 5))
        assert given is not None
        (found,) = load_reservations(load_cleanup(self.home).processes.reservations_file)
        self.assertEqual(
            (found.machine, found.owner, found.pid, found.process_started_at, found.expires_at),
            (given.machine_id, given.owner, given.pid, given.process_started_at, given.expires_at),
        )

    def test_finished_stages_and_branch_names_are_those_of_the_request_state(self) -> None:
        state, config = parse_state_settings({}), load_cleanup(self.home)
        self.assertEqual(set(config.facts.finished_stages), set(state.roles.terminal))
        self.assertEqual(
            config.git.branch_template.replace("{owner}", "cart-total"),
            state.branch_template.replace("{id}", "cart-total"),
        )
        self.assertIn(state.base_ref, config.git.main_refs)


if __name__ == "__main__":
    unittest.main()

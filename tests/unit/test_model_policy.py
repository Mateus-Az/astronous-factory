"""Behavior of the model policy: owner rules, measured history, retries, availability and the CLI."""

import contextlib
import copy
import io
import json
import random
import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError, StateError
from astronous.routing import model_policy
from astronous.routing.model_policy import Account, DiffSummary, Outcome, Request, choose, parse_policy
from astronous.routing.model_policy.policy import BUNDLED_POLICY

CHEAP = ("provider-a", "model-small", "medium")
STRONG = ("provider-a", "model-large", "high")
OTHER = ("provider-b", "model-mid", "medium")


def policy_data() -> dict[str, Any]:
    cell = {"provider": "provider-a", "model": "model-small", "effort": "medium"}
    return {
        "risk_levels": ["low", "medium", "high"],
        "default_risk": "medium",
        "efforts": ["low", "medium", "high", "max"],
        "ladders": {"effort": ["low", "medium", "high"], "model": ["model-small", "model-large"]},
        "required": [],
        "forbidden": [],
        "provider_priority": ["provider-a", "provider-b"],
        "min_samples": 5,
        "quality_floor": 0.75,
        "strict_quality_floor": 0.85,
        "exploration_every": 0,
        "diff_review": {"role": "reviewer", "large_lines": 350, "small_lines": 120, "small_files": 5},
        "defaults": {"*": {"low": cell, "medium": cell, "high": {**cell, "model": "model-large"}}},
    }


def outcomes(setting: tuple[str, str, str], passed: int, failed: int, **extra: Any) -> list[Outcome]:
    provider, model, effort = setting
    made = [(True, i) for i in range(passed)] + [(False, i) for i in range(failed)]
    return [Outcome("web", "builder", provider, model, effort, ok, **extra) for ok, _ in made]


def build_request(**changes: Any) -> Request:
    return Request(**{"kind": "web", "role": "builder", **changes})


class ChooserCase(unittest.TestCase):
    def decide(
        self,
        request: Request | None = None,
        history: list[Outcome] | None = None,
        availability: dict[str, list[Account]] | None = None,
        **policy_changes: Any,
    ) -> model_policy.Decision:
        policy = parse_policy({**policy_data(), **policy_changes})
        return choose(request or build_request(), policy, history or [], availability)


class OwnerRuleTest(ChooserCase):
    force_strong = {
        "id": "strong",
        "when": {"kind": ["web"]},
        "force": {"provider": "provider-a", "model": "model-large", "effort": "max"},
    }

    def test_owner_rule_beats_a_cheaper_measured_setting(self) -> None:
        history = outcomes(CHEAP, 10, 0, minutes=1.0)
        decision = self.decide(history=history, required=[self.force_strong])
        self.assertEqual(
            ("provider-a", "model-large", "max"), (decision.provider, decision.model, decision.effort)
        )
        self.assertEqual("rule", decision.origin)
        self.assertEqual(("strong",), decision.rules)

    def test_forced_provider_without_account_waits_instead_of_switching(self) -> None:
        availability = {"provider-a": [Account("a1", available=False)]}
        history = outcomes(OTHER, 8, 0)
        decision = self.decide(history=history, availability=availability, required=[self.force_strong])
        self.assertEqual("wait", decision.action)
        self.assertIsNone(decision.account)

    def test_forcing_only_model_blocks_fallback_to_another_provider_with_that_model(self) -> None:
        availability = {"provider-a": [Account("a1", available=False)]}
        same_model_elsewhere = outcomes(("provider-b", "model-small", "medium"), 2, 0)
        rule = {"id": "only-model", "force": {"model": "model-small"}}
        decision = self.decide(history=same_model_elsewhere, availability=availability, required=[rule])
        self.assertEqual("wait", decision.action)

    def test_forbidden_model_is_never_chosen_even_when_history_prefers_it(self) -> None:
        veto = {"id": "no-small", "models": ["small"]}
        history = outcomes(CHEAP, 10, 0, minutes=1.0) + outcomes(STRONG, 6, 0, minutes=9.0)
        decision = self.decide(history=history, forbidden=[veto])
        self.assertEqual("model-large", decision.model)
        self.assertIn("no-small", decision.rules)

    def test_forbidden_model_is_replaced_in_the_default_matrix(self) -> None:
        decision = self.decide(forbidden=[{"id": "no-small", "models": ["small"]}])
        self.assertEqual("model-large", decision.model)

    def test_owner_request_lifts_a_veto_that_allows_it(self) -> None:
        veto = {"id": "no-large", "models": ["large"], "unless_requested": True}
        request = build_request(risk="high")
        self.assertEqual("model-small", self.decide(request, forbidden=[veto]).model)
        asked = build_request(risk="high", owner_requested=True)
        self.assertEqual("model-large", self.decide(asked, forbidden=[veto]).model)

    def test_rules_that_force_different_values_are_refused(self) -> None:
        rules = [
            {"id": "one", "force": {"model": "model-small"}},
            {"id": "two", "force": {"model": "model-large"}},
        ]
        with self.assertRaises(ConfigError):
            self.decide(required=rules)

    def test_forcing_a_forbidden_model_is_refused(self) -> None:
        rules = [{"id": "force", "force": {"model": "model-small"}}]
        with self.assertRaises(ConfigError):
            self.decide(required=rules, forbidden=[{"id": "veto", "models": ["small"]}])

    def test_rule_only_applies_when_its_conditions_match(self) -> None:
        rule = {"id": "risky", "when": {"risk": ["high"]}, "force": {"effort": "max"}}
        self.assertEqual("medium", self.decide(required=[rule]).effort)
        self.assertEqual("max", self.decide(build_request(risk="high"), required=[rule]).effort)


class HistoryTest(ChooserCase):
    def test_cheapest_qualified_setting_wins(self) -> None:
        history = outcomes(CHEAP, 5, 1, minutes=4.0) + outcomes(STRONG, 6, 0, minutes=9.0)
        decision = self.decide(history=history)
        self.assertEqual("history", decision.origin)
        self.assertEqual("model-small", decision.model)
        self.assertEqual(6, decision.basis.samples if decision.basis else 0)

    def test_tokens_decide_when_every_candidate_has_them(self) -> None:
        history = outcomes(CHEAP, 6, 0, minutes=2.0, tokens=900.0) + outcomes(
            STRONG, 6, 0, minutes=8.0, tokens=100.0
        )
        self.assertEqual("model-large", self.decide(history=history).model)

    def test_missing_tokens_on_one_candidate_falls_back_to_minutes_for_all(self) -> None:
        history = outcomes(CHEAP, 6, 0, minutes=10.0, tokens=500.0) + outcomes(STRONG, 6, 0, minutes=1.0)
        self.assertEqual("model-large", self.decide(history=history).model)

    def test_equal_cost_prefers_higher_first_try_rate_then_provider_priority(self) -> None:
        quality_tie = outcomes(CHEAP, 5, 1, minutes=3.0) + outcomes(STRONG, 6, 0, minutes=3.0)
        self.assertEqual("model-large", self.decide(history=quality_tie).model)
        provider_tie = outcomes(("provider-a", "model-a", "medium"), 6, 0, minutes=3.0) + outcomes(
            ("provider-b", "model-z", "medium"), 6, 0, minutes=3.0
        )
        self.assertEqual(
            "provider-b",
            self.decide(history=provider_tie, provider_priority=["provider-b", "provider-a"]).provider,
        )

    def test_exact_sample_count_and_quality_floor_qualify(self) -> None:
        history = outcomes(STRONG, 4, 1, minutes=1.0)
        self.assertEqual("history", self.decide(history=history, min_samples=5, quality_floor=0.8).origin)

    def test_failed_and_stalled_attempts_count_against_a_setting(self) -> None:
        history = outcomes(CHEAP, 4, 4, minutes=1.0) + outcomes(STRONG, 7, 1, minutes=9.0)
        decision = self.decide(history=history)
        self.assertEqual("model-large", decision.model)
        self.assertEqual("model-small", decision.discarded[0].choice.model)
        self.assertIn("0.50", decision.discarded[0].reason)

    def test_too_few_samples_fall_back_to_the_default_matrix(self) -> None:
        decision = self.decide(history=outcomes(STRONG, 4, 0))
        self.assertEqual("default", decision.origin)
        self.assertIn("4 of 5", decision.discarded[0].reason)

    def test_strict_risk_demands_the_higher_quality_floor(self) -> None:
        history = outcomes(STRONG, 8, 2)
        self.assertEqual("history", self.decide(history=history).origin)
        self.assertEqual("default", self.decide(build_request(risk="high"), history=history).origin)

    def test_history_of_other_kinds_and_roles_is_ignored(self) -> None:
        history = [Outcome("api", "builder", *STRONG, True)] * 9 + [
            Outcome("web", "judge", *STRONG, True)
        ] * 9
        self.assertEqual("default", self.decide(history=history).origin)

    def test_same_facts_give_the_same_decision_in_any_order(self) -> None:
        history = (
            outcomes(CHEAP, 6, 0, minutes=3.0)
            + outcomes(STRONG, 6, 0, minutes=3.0)
            + outcomes(OTHER, 6, 0, minutes=3.0)
        )
        expected = self.decide(history=history).as_dict()
        for seed in range(5):
            shuffled = random.Random(seed).sample(history, len(history))
            self.assertEqual(expected, self.decide(history=shuffled).as_dict())


class RetryAndDiffTest(ChooserCase):
    def test_retry_raises_effort_one_step(self) -> None:
        decision = self.decide(build_request(attempt=2))
        self.assertEqual(("escalation", "high"), (decision.origin, decision.effort))

    def test_retry_raises_the_model_when_effort_is_at_the_top(self) -> None:
        history = outcomes(("provider-a", "model-small", "high"), 6, 0)
        decision = self.decide(build_request(attempt=2), history=history)
        self.assertEqual(("model-large", "high"), (decision.model, decision.effort))

    def test_each_failed_attempt_climbs_one_step_effort_first(self) -> None:
        history = outcomes(("provider-a", "model-small", "medium"), 6, 0)
        found = [self.decide(build_request(attempt=number), history=history) for number in range(1, 5)]
        self.assertEqual(
            [(item.model, item.effort) for item in found],
            [
                ("model-small", "medium"),
                ("model-small", "high"),
                ("model-large", "high"),
                ("model-large", "high"),
            ],
        )

    def test_policy_says_how_many_failures_buy_a_step(self) -> None:
        efforts = [
            self.decide(build_request(attempt=number), escalate_after=2).effort for number in (1, 2, 3)
        ]
        self.assertEqual(efforts, ["medium", "medium", "high"])

    def test_retry_never_goes_past_the_top_of_the_ladders(self) -> None:
        history = outcomes(("provider-a", "model-large", "high"), 6, 0)
        decision = self.decide(build_request(attempt=3), history=history)
        self.assertEqual(
            ("model-large", "high", "history"), (decision.model, decision.effort, decision.origin)
        )

    def test_retry_does_not_touch_a_forced_effort(self) -> None:
        rule = {"id": "fixed", "force": {"effort": "low"}}
        decision = self.decide(build_request(attempt=2), required=[rule])
        self.assertEqual("low", decision.effort)

    def test_retry_skips_a_forbidden_model(self) -> None:
        history = outcomes(("provider-a", "model-small", "high"), 6, 0)
        decision = self.decide(
            build_request(attempt=2), history=history, forbidden=[{"id": "v", "models": ["large"]}]
        )
        self.assertEqual("model-small", decision.model)

    def review(self, lines: int, files: int = 2, critical: bool = False, risk: str = "medium") -> str:
        diff = DiffSummary(lines, files, critical)
        return self.decide(build_request(role="reviewer", risk=risk, diff=diff)).model

    def test_large_or_critical_diff_moves_the_reviewer_up(self) -> None:
        self.assertEqual("model-large", self.review(400))
        self.assertEqual("model-large", self.review(10, critical=True))

    def test_small_diff_moves_the_reviewer_down_unless_risk_is_strict(self) -> None:
        history = [Outcome("web", "reviewer", *STRONG, True)] * 6
        small = DiffSummary(80, 3)
        for risk, expected in (("medium", "model-small"), ("high", "model-large")):
            decision = self.decide(build_request(role="reviewer", risk=risk, diff=small), history=history)
            self.assertEqual(expected, decision.model)

    def test_medium_diff_keeps_the_default_reviewer(self) -> None:
        self.assertEqual("model-small", self.review(200))

    def test_diff_does_not_change_a_forced_model(self) -> None:
        rule = {"id": "fixed", "when": {"role": ["reviewer"]}, "force": {"model": "model-small"}}
        request = build_request(role="reviewer", diff=DiffSummary(900, 9, True))
        self.assertEqual("model-small", self.decide(request, required=[rule]).model)

    def test_large_or_critical_diff_uses_top_of_three_step_ladder_and_respects_veto(self) -> None:
        ladders = {"effort": ["low", "medium", "high"], "model": ["model-small", "model-mid", "model-large"]}
        request = build_request(role="reviewer", diff=DiffSummary(400, 2))
        self.assertEqual("model-large", self.decide(request, ladders=ladders).model)
        vetoed = self.decide(request, ladders=ladders, forbidden=[{"id": "no-large", "models": ["large"]}])
        self.assertEqual(("model-small", "default"), (vetoed.model, vetoed.origin))
        same = self.decide(build_request(role="reviewer", diff=DiffSummary(50, 1)), ladders=ladders)
        self.assertEqual(("model-small", "default"), (same.model, same.origin))


class ExplorationTest(ChooserCase):
    def first_task_id(self, explored: bool) -> str:
        history = outcomes(STRONG, 6, 0)
        for number in range(200):
            task_id = f"task-{number}"
            decision = self.decide(build_request(task_id=task_id), history=history, exploration_every=3)
            if (decision.origin == "exploration") == explored:
                return task_id
        raise AssertionError("no task id found")

    def test_one_in_n_tasks_tries_one_effort_step_lower(self) -> None:
        task_id = self.first_task_id(explored=True)
        decision = self.decide(
            build_request(task_id=task_id), history=outcomes(STRONG, 6, 0), exploration_every=3
        )
        self.assertEqual("medium", decision.effort)
        self.assertIn("exploration", decision.reason)
        explored = sum(
            self.decide(
                build_request(task_id=f"rate-{i}"), history=outcomes(STRONG, 6, 0), exploration_every=10
            ).origin
            == "exploration"
            for i in range(100)
        )
        self.assertTrue(1 <= explored <= 25)

    def test_exploration_is_stable_for_the_same_task(self) -> None:
        task_id = self.first_task_id(explored=True)
        history = outcomes(STRONG, 6, 0)
        results = {
            self.decide(build_request(task_id=task_id), history=history, exploration_every=3).effort
            for _ in range(3)
        }
        self.assertEqual({"medium"}, results)

    def test_exploration_never_runs_for_strict_risk_retries_or_forced_effort(self) -> None:
        task_id = self.first_task_id(explored=True)
        history = outcomes(STRONG, 20, 0)
        for changes in ({"risk": "high"}, {"attempt": 2}):
            decision = self.decide(
                build_request(task_id=task_id, **changes), history=history, exploration_every=3
            )
            self.assertNotEqual("exploration", decision.origin)
        rule = {"id": "fixed", "force": {"effort": "high"}}
        decision = self.decide(
            build_request(task_id=task_id), history=history, exploration_every=3, required=[rule]
        )
        self.assertEqual("high", decision.effort)

    def test_a_retry_is_never_an_exploration(self) -> None:
        task_id = self.first_task_id(explored=True)
        request = build_request(task_id=task_id, attempt=2)
        decision = self.decide(request, history=outcomes(CHEAP, 6, 0), exploration_every=3)
        self.assertEqual(("escalation", "high"), (decision.origin, decision.effort))

    def test_exploration_is_off_when_every_is_zero(self) -> None:
        task_id = self.first_task_id(explored=True)
        decision = self.decide(build_request(task_id=task_id), history=outcomes(STRONG, 6, 0))
        self.assertEqual("history", decision.origin)


class AvailabilityTest(ChooserCase):
    def test_least_used_available_account_is_picked(self) -> None:
        accounts = [Account("a1", used=60), Account("a2", used=10), Account("a3", available=False, used=0)]
        self.assertEqual("a2", self.decide(availability={"provider-a": accounts}).account)

    def spread(self, accounts: list[Account], tasks: int) -> list[str | None]:
        running = {account.name: 0 for account in accounts}
        chosen = []
        for number in range(tasks):
            current = [Account(a.name, a.available, a.used, running[a.name], a.recent) for a in accounts]
            account = self.decide(
                build_request(task_id=f"t{number}"), availability={"provider-a": current}
            ).account
            running[account or ""] += 1
            chosen.append(account)
        return chosen

    def test_ten_tasks_opened_between_readings_split_four_three_three(self) -> None:
        chosen = self.spread([Account("a1"), Account("a2"), Account("a3")], 10)
        self.assertEqual([4, 3, 3], [chosen.count(name) for name in ("a1", "a2", "a3")])

    def test_running_agents_count_as_use_before_the_next_reading(self) -> None:
        accounts = [Account("a1", used=10, running=5), Account("a2", used=15)]
        self.assertEqual("a2", self.decide(availability={"provider-a": accounts}).account)

    def test_a_resumed_task_returns_to_its_account_even_when_another_has_less_use(self) -> None:
        accounts = [Account("a1", used=80), Account("a2", used=10)]
        request = build_request(account="a1")
        decision = self.decide(request, availability={"provider-a": accounts})
        self.assertEqual("a1", decision.account)

    def test_an_exhausted_account_moves_only_its_own_tasks(self) -> None:
        accounts = [Account("a1", available=False, used=99), Account("a2", used=50), Account("a3", used=10)]
        availability = {"provider-a": accounts}
        moved = self.decide(build_request(account="a1"), availability=availability)
        stayed = self.decide(build_request(account="a2"), availability=availability)
        self.assertEqual(("a3", "a2"), (moved.account, stayed.account))
        self.assertIn("a1 cannot take the task", moved.reason)

    def test_the_account_of_another_provider_is_not_reported_as_lost(self) -> None:
        decision = self.decide(build_request(account="b1"), availability={"provider-a": [Account("a1")]})
        self.assertEqual("a1", decision.account)
        self.assertNotIn("cannot take", decision.reason)

    def warm(self, minutes: float) -> Account:
        return Account("a2", used=13, recent=(("web-shop", "builder", minutes),))

    def test_a_warm_account_wins_a_near_tie(self) -> None:
        availability = {"provider-a": [Account("a1", used=10), self.warm(20)]}
        decision = self.decide(build_request(project="web-shop"), availability=availability)
        self.assertEqual("a2", decision.account)
        self.assertIn("ran this project and role recently", decision.reason)

    def test_a_warm_account_loses_a_large_gap(self) -> None:
        availability = {
            "provider-a": [Account("a1", used=10), Account("a2", used=40, recent=self.warm(5).recent)]
        }
        self.assertEqual(
            "a1", self.decide(build_request(project="web-shop"), availability=availability).account
        )

    def test_a_cold_or_other_role_account_gets_no_preference(self) -> None:
        for recent in (self.warm(61).recent, (("web-shop", "reviewer", 1.0),), (("other", "builder", 1.0),)):
            availability = {"provider-a": [Account("a1", used=10), Account("a2", used=13, recent=recent)]}
            decision = self.decide(build_request(project="web-shop"), availability=availability)
            self.assertEqual("a1", decision.account)

    def test_same_facts_in_any_order_give_the_same_account(self) -> None:
        accounts = [
            Account("a1", used=10),
            Account("a2", used=10),
            Account("a3", used=30, running=1),
            self.warm(3),
        ]
        expected = self.decide(
            build_request(project="web-shop"), availability={"provider-a": accounts}
        ).account
        generator = random.Random(7)
        for _ in range(20):
            generator.shuffle(accounts)
            decision = self.decide(build_request(project="web-shop"), availability={"provider-a": accounts})
            self.assertEqual(expected, decision.account)

    def test_equal_accounts_are_chosen_by_name_in_any_order(self) -> None:
        accounts = [Account("a3", used=5), Account("a1", used=5), Account("a2", used=5)]
        generator = random.Random(3)
        for _ in range(10):
            generator.shuffle(accounts)
            self.assertEqual("a1", self.decide(availability={"provider-a": accounts}).account)

    def test_the_policy_names_must_be_valid_numbers(self) -> None:
        with self.assertRaises(ConfigError):
            parse_policy({**policy_data(), "affinity_tolerance_pct": -1})

    def test_provider_without_a_free_account_is_skipped_by_history(self) -> None:
        history = outcomes(CHEAP, 8, 0, minutes=1.0) + outcomes(OTHER, 8, 0, minutes=5.0)
        availability = {"provider-a": [Account("a1", available=False)], "provider-b": [Account("b1")]}
        decision = self.decide(history=history, availability=availability)
        self.assertEqual(("provider-b", "b1"), (decision.provider, decision.account))
        self.assertIn("no usable account", decision.discarded[0].reason)

    def test_exhausted_provider_falls_back_to_a_measured_alternative(self) -> None:
        history = outcomes(OTHER, 2, 0)
        availability = {"provider-a": [Account("a1", available=False)]}
        decision = self.decide(history=history, availability=availability)
        self.assertEqual(("run", True, "provider-b"), (decision.action, decision.fallback, decision.provider))

    def test_fallback_picks_the_highest_first_try_rate_among_usable_alternatives(self) -> None:
        weak = ("provider-b", "model-small", "low")
        steady = ("provider-b", "model-mid", "high")
        history = outcomes(weak, 1, 3) + outcomes(steady, 4, 0)
        availability = {"provider-a": [Account("a1", available=False)]}
        decision = self.decide(history=history, availability=availability)
        self.assertEqual(("run", True, "model-mid"), (decision.action, decision.fallback, decision.model))

    def test_exhausted_provider_without_an_alternative_waits(self) -> None:
        availability = {"provider-a": [Account("a1", available=False)]}
        decision = self.decide(availability=availability)
        self.assertEqual(("wait", False), (decision.action, decision.fallback))
        self.assertIn("provider-a", decision.reason)

    def test_rule_can_block_fallback_without_forcing_a_provider(self) -> None:
        history = outcomes(("provider-b", "model-mid", "max"), 2, 0)
        availability = {"provider-a": [Account("a1", available=False)]}
        rule = {"id": "max-only", "force": {"effort": "max"}}
        self.assertEqual(
            "run", self.decide(history=history, availability=availability, required=[rule]).action
        )
        blocking = {**rule, "blocks_fallback": True}
        self.assertEqual(
            "wait", self.decide(history=history, availability=availability, required=[blocking]).action
        )

    def test_provider_with_no_listed_accounts_is_usable(self) -> None:
        decision = self.decide(availability={"provider-b": [Account("b1", available=False)]})
        self.assertEqual(("run", None), (decision.action, decision.account))

    def test_fallback_never_uses_a_forbidden_model(self) -> None:
        history = outcomes(OTHER, 8, 0)
        availability = {"provider-a": [Account("a1", available=False)]}
        decision = self.decide(
            history=history, availability=availability, forbidden=[{"id": "v", "models": ["mid"]}]
        )
        self.assertEqual("wait", decision.action)


class ProviderListTest(ChooserCase):
    CLOSED = [Account("a1", available=False)]

    def rule(self, **changes: Any) -> dict[str, Any]:
        force = {"providers": ["provider-a", "provider-b"], "model": "model-mid", "effort": "high"}
        return {"id": "hard-work", "force": force, **changes}

    def test_next_listed_provider_runs_the_same_model_and_effort(self) -> None:
        decision = self.decide(availability={"provider-a": self.CLOSED}, required=[self.rule()])
        self.assertEqual(
            ("run", "provider-b", "model-mid", "high", False),
            (decision.action, decision.provider, decision.model, decision.effort, decision.fallback),
        )

    def test_cell_may_list_providers(self) -> None:
        cell = {"providers": ["provider-a", "provider-b"], "model": "model-mid", "effort": "high"}
        defaults = {"*": dict.fromkeys(policy_data()["risk_levels"], cell)}
        decision = self.decide(availability={"provider-a": self.CLOSED}, defaults=defaults)
        self.assertEqual(("run", "provider-b"), (decision.action, decision.provider))

    def test_task_stays_on_the_listed_provider_of_its_account(self) -> None:
        availability = {"provider-b": [Account("b1")]}
        request = build_request(account="b1")
        decision = self.decide(request, availability=availability, required=[self.rule()])
        self.assertEqual(("provider-b", "b1"), (decision.provider, decision.account))

    def test_exhausted_list_waits_and_names_the_rule(self) -> None:
        availability = {"provider-a": self.CLOSED, "provider-b": [Account("b1", available=False)]}
        history = outcomes(("provider-c", "model-mid", "high"), 8, 0)
        rule = self.rule(fallback="none")
        decision = self.decide(history=history, availability=availability, required=[rule])
        self.assertEqual("wait", decision.action)
        self.assertIn("hard-work", decision.reason)

    def test_only_a_listed_fallback_takes_over(self) -> None:
        availability = {"provider-a": self.CLOSED, "provider-b": [Account("b1", available=False)]}
        history = outcomes(("provider-c", "model-mid", "high"), 5, 0)
        history += outcomes(("provider-d", "model-mid", "high"), 8, 0)
        rule = self.rule(fallback=["provider-c"])
        decision = self.decide(history=history, availability=availability, required=[rule])
        self.assertEqual(("run", "provider-c", True), (decision.action, decision.provider, decision.fallback))

    def test_rule_without_a_list_leaves_the_decision_as_before(self) -> None:
        rule = {"id": "one", "force": {"provider": "provider-a"}}
        told = self.decide(required=[rule]).as_dict()
        self.assertFalse({"providers", "limit"} & set(told))

    def test_ambiguous_lists_are_refused(self) -> None:
        both = {"id": "x", "force": {"provider": "provider-a", "providers": ["provider-b"]}}
        twice = self.rule(fallback="none", blocks_fallback=False)
        for rule in (both, twice):
            with self.assertRaises(ConfigError):
                self.decide(required=[rule])
        other = {"id": "y", "force": {"provider": "provider-b"}}
        with self.assertRaises(ConfigError):
            self.decide(required=[self.rule(), other])


class PolicyValidationTest(unittest.TestCase):
    def refused(self, mutate: Any) -> None:
        data = copy.deepcopy(policy_data())
        mutate(data)
        with self.assertRaises(ConfigError):
            parse_policy(data)

    def test_bundled_default_policy_is_valid(self) -> None:
        self.assertEqual("medium", model_policy.load_policy(BUNDLED_POLICY).default_risk)

    def test_unknown_names_are_refused_instead_of_ignored(self) -> None:
        self.refused(lambda d: d.update(default_risk="critical"))
        self.refused(lambda d: d["ladders"].update(effort=["low", "extreme"]))
        self.refused(lambda d: d["defaults"]["*"]["low"].update(effort="extreme"))
        self.refused(lambda d: d.update(required=[{"id": "r", "force": {"effort": "extreme"}}]))
        self.refused(
            lambda d: d.update(
                required=[{"id": "r", "when": {"risk": ["critical"]}, "force": {"model": "m"}}]
            )
        )
        self.refused(lambda d: d.update(forbidden=[{"id": "r", "when": {"color": ["red"]}, "models": ["m"]}]))

    def test_empty_ladders_and_incomplete_rules_are_refused(self) -> None:
        self.refused(lambda d: d["ladders"].update(model=[]))
        self.refused(lambda d: d.update(required=[{"id": "r", "force": {}}]))
        self.refused(lambda d: d.update(required=[{"force": {"model": "m"}}]))
        self.refused(lambda d: d.update(forbidden=[{"id": "r"}]))

    def test_default_matrix_must_cover_every_risk_and_the_catch_all_role(self) -> None:
        self.refused(lambda d: d["defaults"]["*"].pop("high"))
        self.refused(lambda d: d.update(defaults={"builder": d["defaults"]["*"]}))

    def test_thresholds_must_make_sense(self) -> None:
        self.refused(lambda d: d.update(strict_quality_floor=0.5))
        self.refused(lambda d: d.update(min_samples=0))
        self.refused(lambda d: d["diff_review"].update(small_lines=500))

    def test_unknown_request_risk_is_refused(self) -> None:
        with self.assertRaises(ConfigError):
            choose(build_request(risk="critical"), parse_policy(policy_data()), [])


class HistoryFileTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "history.jsonl"

    def test_record_round_trip_and_missing_file_is_empty(self) -> None:
        self.assertEqual([], model_policy.read_history(self.path))
        outcome = Outcome("web", "builder", *STRONG, True, task_id="t1", minutes=3.0)
        model_policy.append_outcome(self.path, outcome)
        self.assertEqual([outcome], model_policy.read_history(self.path))

    def test_last_record_of_a_task_is_its_outcome(self) -> None:
        model_policy.append_outcome(self.path, Outcome("web", "builder", *STRONG, True, task_id="t1"))
        model_policy.append_outcome(self.path, Outcome("web", "builder", *STRONG, False, task_id="t1"))
        model_policy.append_outcome(self.path, Outcome("web", "builder", *STRONG, True))
        self.assertEqual([False, True], [o.first_try_ok for o in model_policy.read_history(self.path)])

    def test_corrupt_line_is_reported_not_skipped(self) -> None:
        self.path.write_text('{"kind": "web"}\n', encoding="utf-8")
        with self.assertRaisesRegex(StateError, "line 1"):
            model_policy.read_history(self.path)
        self.path.write_text("not json\n", encoding="utf-8")
        with self.assertRaisesRegex(StateError, "line 1"):
            model_policy.read_history(self.path)

    def test_negative_measures_are_refused(self) -> None:
        record = {
            "kind": "k",
            "role": "r",
            "provider": "p",
            "model": "m",
            "effort": "e",
            "first_try_ok": True,
            "minutes": -1,
        }
        self.path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        with self.assertRaises(StateError):
            model_policy.read_history(self.path)
        for bad in (
            {**record, "minutes": 0, "first_try_ok": "yes"},
            {**record, "minutes": 0, "task_id": 123},
        ):
            self.path.write_text(json.dumps(bad) + "\n", encoding="utf-8")
            with self.assertRaises(StateError):
                model_policy.read_history(self.path)


class CommandLineTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.policy = self.root / "policy.yaml"
        self.policy.write_text(json.dumps(policy_data()), encoding="utf-8")
        self.history = self.root / "history.jsonl"

    def run_cli(self, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        base = ["--policy", str(self.policy), "--history", str(self.history)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = model_policy.main([*base, *argv])
        return code, out.getvalue() + err.getvalue()

    def test_choose_exits_zero_to_run_and_two_to_wait(self) -> None:
        code, text = self.run_cli("choose", "--kind", "web", "--role", "builder")
        self.assertEqual((0, "run"), (code, json.loads(text)["action"]))
        availability = self.root / "availability.json"
        availability.write_text(
            json.dumps({"accounts": [{"provider": "provider-a", "account": "a1", "available": False}]}),
            encoding="utf-8",
        )
        code, text = self.run_cli(
            "choose", "--kind", "web", "--role", "builder", "--availability", str(availability)
        )
        self.assertEqual((2, "wait"), (code, json.loads(text)["action"]))

    def test_bad_input_exits_one_and_names_the_problem(self) -> None:
        code, text = self.run_cli("choose", "--kind", "web", "--role", "builder", "--risk", "critical")
        self.assertEqual(1, code)
        self.assertIn("unknown risk", text)
        self.assertEqual(1, self.run_cli("choose")[0])

    def test_recorded_results_reach_the_table_and_the_choice(self) -> None:
        for number in range(6):
            args = ["record", "--kind", "web", "--role", "builder", "--provider", "provider-b"]
            self.run_cli(
                *args, "--model", "model-mid", "--effort", "low", "--minutes", "2", "--task-id", f"t{number}"
            )
        code, text = self.run_cli("table")
        self.assertEqual(0, code)
        self.assertEqual(6, json.loads(text)[0]["settings"][0]["samples"])
        _, text = self.run_cli("choose", "--kind", "web", "--role", "builder")
        self.assertEqual(("history", "model-mid"), (json.loads(text)["origin"], json.loads(text)["model"]))

    def test_check_accepts_a_valid_policy_and_refuses_a_broken_one(self) -> None:
        self.assertEqual(0, self.run_cli("check")[0])
        self.policy.write_text("risk_levels: []", encoding="utf-8")
        self.assertEqual(1, self.run_cli("check")[0])

    def test_choose_cli_passes_diff_files_and_critical_flags(self) -> None:
        code, text = self.run_cli(
            "choose",
            "--kind",
            "web",
            "--role",
            "reviewer",
            "--diff-lines",
            "10",
            "--diff-files",
            "2",
            "--critical",
        )
        self.assertEqual(
            (0, "model-large", "post-diff"), (code, json.loads(text)["model"], json.loads(text)["origin"])
        )


class RobustInputTest(ChooserCase):
    def test_a_result_the_history_cannot_read_back_is_refused_before_it_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "history.jsonl"
            for bad in (
                Outcome("web", "builder", *STRONG, True, minutes=-1.0),
                Outcome("web", "builder", *STRONG, True, tokens=float("nan")),
                Outcome("", "builder", *STRONG, True),
            ):
                with self.assertRaises(StateError):
                    model_policy.append_outcome(history, bad)
            self.assertEqual([], model_policy.read_history(history))

    def test_record_command_refuses_a_negative_duration_and_keeps_the_history_readable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "history.jsonl"
            args = ["--history", str(history), "record", "--kind", "web", "--role", "builder"]
            args += ["--provider", "p", "--model", "m", "--effort", "low", "--minutes", "-3"]
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(1, model_policy.main(args))
            self.assertEqual([], model_policy.read_history(history))

    def test_non_finite_numbers_are_refused_in_history_availability_and_policy(self) -> None:
        record = {
            "kind": "k",
            "role": "r",
            "provider": "p",
            "model": "m",
            "effort": "e",
            "first_try_ok": True,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.jsonl"
            path.write_text(json.dumps({**record, "minutes": float("nan")}) + "\n", encoding="utf-8")
            with self.assertRaises(StateError):
                model_policy.read_history(path)
            path.write_text(json.dumps({**record, "tokens": float("inf")}) + "\n", encoding="utf-8")
            with self.assertRaises(StateError):
                model_policy.read_history(path)
            accounts = Path(directory) / "accounts.yaml"
            accounts.write_text(
                "accounts: [{provider: provider-a, account: a1, used_pct: .nan}]\n", encoding="utf-8"
            )
            with self.assertRaises(ConfigError):
                model_policy.load_availability(accounts)
            accounts.write_text(
                "accounts: [{provider: provider-a, account: a1, recent: [{project: p, role: r, minutes: .inf}]}]\n"
            )
            with self.assertRaises(ConfigError):
                model_policy.load_availability(accounts)
            for broken in (
                "provider-a:\n  - {account: a1, running: -1}\n",
                "provider-a:\n  - {account: a1, running: 1.5}\n",
                "provider-a:\n  - {account: a1, recent: [{role: r, minutes: 1}]}\n",
                "provider-a:\n  - {account: a1, recent: [{project: p, role: 7, minutes: 1}]}\n",
            ):
                accounts.write_text(broken, encoding="utf-8")
                with self.assertRaises(ConfigError):
                    model_policy.load_availability(accounts)
        for key in ("expected_use_per_task", "affinity_tolerance_pct", "cache_ttl_minutes"):
            with self.assertRaises(ConfigError):
                parse_policy({**policy_data(), key: float("inf")})
            with self.assertRaises(ConfigError):
                parse_policy({**policy_data(), key: float("nan")})

    def test_an_attempt_below_one_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "attempt"):
            self.decide(build_request(attempt=0))


class StickyAccountTest(ChooserCase):
    history = outcomes(CHEAP, 8, 0, minutes=5.0) + outcomes(OTHER, 8, 0, minutes=1.0)
    availability = {"provider-a": [Account("a1", used=90)], "provider-b": [Account("b1", used=5)]}

    def test_history_alone_prefers_the_cheaper_provider(self) -> None:
        decision = self.decide(history=self.history, availability=self.availability)
        self.assertEqual(("provider-b", "b1"), (decision.provider, decision.account))

    def test_a_resumed_task_stays_on_its_account_even_when_another_provider_is_cheaper(self) -> None:
        multi = {
            "provider-a": [Account("a1", used=90), Account("a2", used=50)],
            "provider-b": [Account("b1", used=5)],
        }
        decision = self.decide(build_request(account="a1"), self.history, multi)
        self.assertEqual(("provider-a", "a1", "run"), (decision.provider, decision.account, decision.action))

    def test_a_task_leaves_its_account_when_that_account_has_no_quota(self) -> None:
        closed = {
            "provider-a": [Account("a1", available=False), Account("a2", available=True)],
            "provider-b": [Account("b1")],
        }
        decision = self.decide(build_request(account="a1"), self.history, closed)
        self.assertEqual(("provider-b", "b1"), (decision.provider, decision.account))


class ReviewDefectsTest(ChooserCase):
    def test_small_diff_does_not_undo_retry_escalation(self) -> None:
        history = [Outcome("web", "reviewer", "provider-a", "model-small", "high", True)] * 6
        request = build_request(role="reviewer", attempt=2, diff=DiffSummary(lines=20, files=1))
        decision = self.decide(request, history=history)
        self.assertEqual("model-large", decision.model)

    def test_fallback_refuses_below_floor_and_keeps_tasks_own_account(self) -> None:
        closed_a = {
            "provider-a": [Account("a1", available=False)],
            "provider-b": [Account("b1")],
            "provider-c": [Account("c1")],
        }
        failing = outcomes(OTHER, 0, 5)
        self.assertEqual("wait", self.decide(history=failing, availability=closed_a).action)
        both_good = outcomes(OTHER, 2, 0) + outcomes(("provider-c", "model-mid", "medium"), 2, 0)
        kept = self.decide(build_request(account="c1"), history=both_good, availability=closed_a)
        self.assertEqual(("provider-c", "c1"), (kept.provider, kept.account))

    def test_same_task_id_in_different_roles_keeps_both_outcomes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.jsonl"
            model_policy.append_outcome(path, Outcome("web", "builder", *STRONG, True, task_id="t1"))
            model_policy.append_outcome(path, Outcome("web", "reviewer", *STRONG, True, task_id="t1"))
            roles = sorted(item.role for item in model_policy.read_history(path))
            self.assertEqual(["builder", "reviewer"], roles)

    def test_one_exhausted_window_closes_the_account_and_the_fullest_one_is_its_use(self) -> None:
        rows = [
            {"provider": "p", "account": "a1", "window": "short", "used_pct": 90, "renewed_since_read": True},
            {"provider": "p", "account": "a1", "window": "long", "used_pct": 30, "status": "ok"},
            {"provider": "p", "account": "a2", "window": "short", "used_pct": 100, "status": "exhausted"},
            {"provider": "p", "account": "a2", "window": "long", "used_pct": None, "status": "unknown"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "forecast.json"
            path.write_text(json.dumps({"accounts": rows}), encoding="utf-8")
            found = model_policy.load_availability(path)["p"]
        self.assertEqual(
            [("a1", True, 30.0), ("a2", False, 100.0)], [(a.name, a.available, a.used) for a in found]
        )

    def test_availability_rejects_negative_empty_and_duplicate_accounts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            accounts = Path(directory) / "accounts.yaml"
            for content in (
                "accounts: [{provider: p, account: a1, used_pct: -5}]\n",
                "accounts: [{provider: p, account: '', used_pct: 0}]\n",
                "accounts: [{provider: p, account: a1, recent: [{project: p, role: builder, minutes: -1}]}]\n",
                "accounts: [{provider: p, account: a1}, {provider: p, account: a1, available: false}]\n",
            ):
                accounts.write_text(content, encoding="utf-8")
                with self.subTest(content=content), self.assertRaises(ConfigError):
                    model_policy.load_availability(accounts)
        future_warm = Account("a2", used=12, recent=(("web-shop", "builder", -5.0),))
        availability = {"provider-a": [Account("a1", used=10), future_warm]}
        self.assertEqual(
            "a1", self.decide(build_request(project="web-shop"), availability=availability).account
        )


if __name__ == "__main__":
    unittest.main()

"""Limits, fairness and placement: pure decisions, with shuffled input where the order must not matter."""

import random
import unittest
from collections import Counter
from dataclasses import replace
from typing import Any
from unittest import mock

from astronous.config.model import Account, Machine, Provider
from astronous.config.rules import parse_model_policy
from astronous.coordinator.capacity import AccountStatus, Fleet, MachineStatus, Pools, all_limits
from astronous.coordinator.fairness import Candidate, Share, order
from astronous.coordinator.placement import Offers, Task
from astronous.coordinator.planning import describe_candidate
from astronous.coordinator.quota import judge
from astronous.engine.subjects import BUILDER_SLOT, Subject, Work, WorkStatus
from tests.unit.test_coordinator_world import FLOW, HEARTBEAT, WorldTest, make_configuration

NOW = 1_000_000.0
GB = 1024**3


def read_week(used_percent: float, resets_at: float = NOW + 3600) -> dict[str, Any]:
    return {"week": {"used": used_percent, "resets_at": resets_at, "read_at": NOW}}


def waiting(project: str, count: int, **values: Any) -> list[Candidate]:
    return [Candidate(f"{project}/{number}", project, float(number), **values) for number in range(count)]


class FairnessTest(unittest.TestCase):
    def test_fair_order(self) -> None:
        shares = {"large": Share(0, 2), "small": Share(0, 1)}
        candidates = waiting("large", 300) + waiting("small", 300)
        result = order(candidates, shares)
        self.assertEqual(Counter(item.project for item in result[:300]), {"large": 200, "small": 100})
        for seed in range(20):
            random.Random(seed).shuffle(candidates)
            self.assertEqual(order(candidates, shares), result)

    def test_single_request_starts_within_a_round_of_a_crowded_neighbour(self) -> None:
        result = order(waiting("crowded", 10_000) + waiting("quiet", 1), {})
        self.assertLess([item.project for item in result].index("quiet"), 2)

    def test_project_that_already_uses_more_goes_later(self) -> None:
        shares = {"busy": Share(5), "idle": Share(0)}
        result = order(waiting("busy", 5) + waiting("idle", 5), shares)
        self.assertEqual([item.project for item in result[:5]], ["idle"] * 5)

    def test_work_in_progress_then_returned_then_waiting_time_with_priority(self) -> None:
        hour = 3600.0
        candidates = [
            Candidate("new", "web-shop", since=hour),
            Candidate("old", "web-shop", since=0.0),
            Candidate("urgent", "web-shop", since=2 * hour, priority=5),
            Candidate("returned", "web-shop", since=3 * hour, has_started=True),
            Candidate("running", "web-shop", since=4 * hour, in_progress=True),
        ]
        names = [item.subject for item in order(candidates, {})]
        self.assertEqual(names, ["running", "returned", "urgent", "old", "new"])

    def test_a_review_goes_before_a_build_that_waits_longer(self) -> None:
        def describe(name: str, stage: str, since: float) -> Candidate:
            work = Work(name, BUILDER_SLOT, 1, "-", 1, WorkStatus.FINISHED, has_started=True)
            subject = Subject("request", name, stage, since=since, repository="web-shop", work=(work,))
            return describe_candidate(FLOW, subject)

        candidates = [
            describe("build", "build", 1.0),
            describe("late", "review", 3.0),
            describe("early", "review", 2.0),
        ]
        names = [item.subject.partition("/")[2] for item in order(candidates, {})]
        self.assertEqual(names, ["early", "late", "build"])

    def test_started_then_tried_to_start_then_new(self) -> None:
        def describe(name: str, stage: str, since: float, has_started: bool) -> Candidate:
            work = Work(name, BUILDER_SLOT, 1, "-", 1, WorkStatus.FAILED, has_started=has_started)
            subject = Subject("request", name, stage, since=since, repository="web-shop", work=(work,))
            return describe_candidate(FLOW, subject)

        candidates = [
            describe("new", "queue", 1.0, False),
            describe("not-launched", "build", 2.0, False),
            describe("reviewed", "review", 3.0, True),
            describe("came-back", "queue", 4.0, True),
        ]
        names = [item.subject.partition("/")[2] for item in order(candidates, {})]
        self.assertEqual(names, ["reviewed", "came-back", "not-launched", "new"])


class CapacityTest(WorldTest):
    def fleet(self, machine: MachineStatus, now: float = NOW, **account: Any) -> Fleet:
        configuration = make_configuration(
            self.folder,
            machines={
                "machine-a": Machine(
                    "machine-a", {"agent": 4, "memory": 32 * GB}, {"memory": 4 * GB, "disk": GB}
                )
            },
        )
        return Fleet(configuration, {"machine-a": machine}, {"account-a": AccountStatus(**account)}, now)

    def limit(self, fleet: Fleet, name: str) -> tuple[int, str]:
        found = all_limits(fleet)[name]
        return found.value, found.reason

    def test_measured_memory_lowers_the_limit_once(self) -> None:
        free = {"memory": 10.0 * GB, "disk": 5.0 * GB}
        status = MachineStatus("active", NOW + 60, NOW, free, {"memory": 8 * GB})
        self.assertEqual(self.limit(self.fleet(status), "machine:machine-a/memory")[0], 14 * GB)
        plenty = replace(status, free={"memory": 60.0 * GB, "disk": 5.0 * GB})
        self.assertEqual(self.limit(self.fleet(plenty), "machine:machine-a/memory")[0], 32 * GB)

    def test_machine_without_reading_lease_or_disk_takes_nothing(self) -> None:
        good = MachineStatus("active", NOW + 60, NOW, {"memory": 40.0 * GB, "disk": 5.0 * GB})
        self.assertEqual(self.limit(self.fleet(good), "machine:machine-a/agent"), (4, ""))
        cases = {
            "no recent reading": replace(good, seen_at=NOW - 3 * HEARTBEAT - 1),
            "not connected": replace(good, lease_until=NOW),
            "draining": replace(good, state="draining"),
            "less free disk": replace(good, free={"memory": 40.0 * GB, "disk": 0.5 * GB}),
        }
        for expected, status in cases.items():
            value, reason = self.limit(self.fleet(status), "machine:machine-a/agent")
            self.assertEqual(value, 0)
            self.assertIn(expected, reason)

    def test_paused_or_disabled_account_has_no_places(self) -> None:
        status = MachineStatus("active", NOW + 60, NOW)
        self.assertEqual(self.limit(self.fleet(status), "account:account-a"), (30, ""))
        paused = self.fleet(status, paused_until=NOW + 1, reason="quota")
        self.assertEqual(self.limit(paused, "account:account-a"), (0, "paused: quota"))
        closed = Account("account-a", "provider-a", "", ("machine-a",), 30, enabled=False)
        disabled = replace(
            paused, configuration=replace(paused.configuration, accounts={"account-a": closed})
        )
        self.assertEqual(self.limit(disabled, "account:account-a")[0], 0)

    def test_every_limit_holds(self) -> None:
        """Place and release at random; no pool passes its limit, and a rebuild gives the same totals."""
        limits = {"factory": 12, "project:p0": 7, "project:p1": 9, "machine:m0/cpu": 10, "machine:m1/cpu": 6}
        pools, open_jobs, generator = Pools(), dict[str, dict[str, int]](), random.Random(7)
        for number in range(1000):
            uses = {
                "factory": 1,
                f"project:p{generator.randrange(2)}": 1,
                f"machine:m{generator.randrange(2)}/cpu": generator.randint(1, 3),
            }
            used = pools.used()
            if all(used.get(name, 0) + count <= limits[name] for name, count in uses.items()):
                open_jobs[f"job-{number}"] = uses
                pools.take(f"job-{number}", uses)
                pools.take(f"job-{number}", uses)
            elif open_jobs:
                name = generator.choice(sorted(open_jobs))
                self.assertEqual(pools.release(name), open_jobs.pop(name))
                self.assertEqual(pools.release(name), {})
            self.assertTrue(all(count <= limits[name] for name, count in pools.used().items()))
        rebuilt = Pools()
        for name, uses in open_jobs.items():
            rebuilt.take(name, uses)
        self.assertEqual(rebuilt.used(), pools.used())


class PlacementTest(WorldTest):
    def offers(self, used_percent: dict[str, float], recent: Any = None, **changes: Any) -> Offers:
        accounts = {
            name: Account(name, "provider-a", "", ("machine-a", "machine-b"), 30, True)
            for name in used_percent
        }
        configuration = make_configuration(self.folder, accounts=accounts, **changes)
        machines = {name: MachineStatus("active", NOW + 60, NOW) for name in configuration.machines}
        statuses = {
            name: AccountStatus(quota=judge(accounts[name], read_week(value), NOW))
            for name, value in used_percent.items()
        }
        fleet = Fleet(configuration, machines, statuses, NOW)
        limits = {name: limit.value for name, limit in all_limits(fleet).items()}
        return Offers(fleet, limits, parse_model_policy({}), recent or {})

    def accounts(self, offers: Offers, used: dict[str, int], task: Task) -> list[str]:
        value = offers.for_agent(task, used).value
        assert isinstance(value, list)
        return [str(offer["account"]) for offer in value]

    def test_ten_new_tasks_spread_over_three_equal_accounts(self) -> None:
        offers = self.offers({"account-a": 0.0, "account-b": 0.0, "account-c": 0.0})
        used: dict[str, int] = {}
        for number in range(10):
            first = self.accounts(
                offers, used, Task(f"request/r-{number}", "web-shop", "default", "builder")
            )[0]
            used[f"account:{first}"] = used.get(f"account:{first}", 0) + 1
        self.assertEqual(sorted(used.values()), [3, 3, 4])

    def test_a_task_keeps_its_account_until_it_is_paused(self) -> None:
        offers = self.offers({"account-a": 0.0, "account-b": 90.0})
        task = Task("request/r-1", "web-shop", "default", "builder", account="account-b", machine="machine-b")
        self.assertEqual(set(self.accounts(offers, {}, task)), {"account-b"})
        first = offers.for_agent(task, {}).value[0]  # type: ignore[index]
        self.assertEqual(first["machine"], "machine-b")  # type: ignore[index, call-overload]
        paused = {**offers.fleet.accounts, "account-b": AccountStatus(NOW + 60, "quota")}
        moved = replace(offers, fleet=replace(offers.fleet, accounts=paused))
        self.assertEqual(set(self.accounts(moved, {}, task)), {"account-a"})

    def test_warm_account_wins_a_near_tie_and_loses_a_large_gap(self) -> None:
        recent = {"account-b": (("web-shop", "builder", 5.0),)}
        task = Task("request/r-1", "web-shop", "default", "builder")
        near = self.offers({"account-a": 10.0, "account-b": 12.0}, recent)
        far = self.offers({"account-a": 10.0, "account-b": 50.0}, recent)
        self.assertEqual(self.accounts(near, {}, task)[0], "account-b")
        self.assertEqual(self.accounts(far, {}, task)[0], "account-a")

    def test_tests_run_only_on_the_reference_machine(self) -> None:
        machines = {
            "machine-a": Machine("machine-a", {"cpu": 16}),
            "machine-b": Machine("machine-b", {"cpu": 16}, reference=True),
        }
        offers = self.offers({"account-a": 0.0}, machines=machines)
        project = offers.fleet.configuration.projects["web-shop"]
        found = {
            job: [offer["machine"] for offer in offers.for_command(project, job, {}).value]  # type: ignore[union-attr, index, call-overload]
            for job in ("gate", "tests")
        }
        self.assertEqual(found, {"gate": ["machine-a", "machine-b"], "tests": ["machine-b"]})

    def test_paid_machine_is_the_last_choice(self) -> None:
        machines = {
            "machine-a": Machine("machine-a", {"cpu": 16}, paid=True),
            "machine-b": Machine("machine-b", {"cpu": 16}),
        }
        offers = self.offers({"account-a": 0.0}, machines=machines)
        project = offers.fleet.configuration.projects["web-shop"]
        found = offers.for_command(project, "gate", {"machine:machine-b/cpu": 8}).value
        self.assertEqual([offer["machine"] for offer in found], ["machine-b", "machine-a"])  # type: ignore[union-attr, index, call-overload]

    def test_fallback_never_takes_a_forbidden_model_and_says_what_it_did(self) -> None:
        providers = {"provider-a": Provider("provider-a", "events", ("model-x", "model-y"), 30)}
        offers = self.offers({"account-a": 0.0}, providers=providers)
        veto = {"forbidden": [{"id": "no-x", "models": ["model-x"]}]}
        task = Task("request/r-1", "web-shop", "default", "builder")
        found = replace(offers, policy=parse_model_policy(veto)).for_agent(task, {}).value[0]  # type: ignore[index]
        self.assertEqual(found["model"], "model-y")  # type: ignore[index, call-overload]
        self.assertEqual(found["policy"], "provider-a model-large at medium (default)")  # type: ignore[index, call-overload]

    def test_work_waits_with_the_reason_when_the_ladder_is_forbidden(self) -> None:
        providers = {"provider-a": Provider("provider-a", "events", ("model-large", "model-small"), 30)}
        offers = self.offers({"account-a": 0.0}, providers=providers)
        vetoed = parse_model_policy({"forbidden": [{"id": "none", "models": ["model"]}]})
        task = Task("request/r-1", "web-shop", "default", "builder")
        fact = replace(offers, policy=vetoed).for_agent(task, {})
        self.assertEqual(fact.value, [])
        self.assertIn("every model on the ladder is forbidden", fact.reason)

    def test_reason_names_the_vetoed_provider_and_only_the_closed_accounts(self) -> None:
        providers = {
            "provider-a": Provider("provider-a", "events", ("model-x",), 30),
            "provider-b": Provider("provider-b", "events", ("model-y",), 30),
        }
        offers = self.offers({"account-a": 0.0}, providers=providers)
        configuration = offers.fleet.configuration
        other = Account("account-b", "provider-b", "", ("machine-a",), 30, True)
        configuration = replace(configuration, accounts={**configuration.accounts, "account-b": other})
        paused = {**offers.fleet.accounts, "account-b": AccountStatus(NOW + 60, "quota")}
        fleet = replace(offers.fleet, configuration=configuration, accounts=paused)
        veto = parse_model_policy({"forbidden": [{"id": "no-x", "models": ["model-x"]}]})
        task = Task("request/r-1", "web-shop", "default", "builder")
        reason = replace(offers, fleet=fleet, policy=veto).for_agent(task, {}).reason
        self.assertEqual(
            reason,
            "the model policy forbids every model of provider-a (no-x); "
            "no account takes work (account-b: paused: quota)",
        )

    def test_provider_whose_accounts_are_closed_says_why(self) -> None:
        offers = self.offers({"account-a": 0.0})
        closed = replace(offers.fleet, accounts={"account-a": AccountStatus(NOW + 60, "quota")})
        fact = replace(offers, fleet=closed).for_agent(
            Task("request/r-1", "web-shop", "default", "builder"), {}
        )
        self.assertEqual(fact.value, [])
        self.assertIn("account-a: paused: quota", fact.reason)

    def test_another_provider_takes_over_unless_a_rule_fixes_it(self) -> None:
        providers = {
            name: Provider(name, "events", ("model-large",), 30) for name in ("provider-a", "provider-b")
        }
        offers = self.offers({"account-a": 0.0}, providers=providers)
        configuration = offers.fleet.configuration
        other = Account("account-b", "provider-b", "", ("machine-a",), 30, True)
        configuration = replace(configuration, accounts={**configuration.accounts, "account-b": other})
        fleet = replace(
            offers.fleet,
            configuration=configuration,
            accounts={"account-a": AccountStatus(NOW + 60, "quota")},
        )
        task = Task("request/r-1", "web-shop", "default", "builder")
        self.assertEqual(self.accounts(replace(offers, fleet=fleet), {}, task), ["account-b"])
        fixed = {"id": "fixed", "when": {"role": ["builder"]}, "force": {"provider": "provider-a"}}
        strict = replace(offers, fleet=fleet, policy=parse_model_policy({"required": [fixed]}))
        self.assertEqual(self.accounts(strict, {}, task), [])


class SharedLimitsTest(WorldTest):
    def test_running_agents_never_pass_the_factory_and_a_freed_place_is_used(self) -> None:
        configuration = make_configuration(self.folder)
        small = replace(configuration.factory, agents=3)
        world = self.make_world(factory=small)
        worker = world.join()
        for number in range(8):
            world.request(f"r{number}")
        world.run()
        jobs = worker.claim()
        self.assertEqual(len(jobs), 3)
        self.assertEqual(world.runtime.memory.pools.used()["factory"], 3)
        worker.finish(jobs[0], output={"status": "blocked", "question": "which one?"})
        world.run()
        self.assertEqual(len([job for job in worker.claim() if job["spec"]["kind"] == "agent"]), 1)
        self.assertEqual(world.runtime.memory.pools.used()["factory"], 3)

    def test_request_that_arrives_during_a_cycle_is_not_forgotten(self) -> None:
        world = self.make_world()
        world.join()
        memory = world.runtime.memory
        take_due = memory.take_due

        def take_while_one_arrives(now: float, limit: int) -> list[str]:
            if not world.rows("SELECT 1 FROM subjects"):
                world.request("cart")
            return take_due(now, limit)

        with mock.patch.object(memory, "take_due", take_while_one_arrives):
            world.run()
        self.assertEqual(world.stage("request/cart"), "build")

    def test_a_place_wakes_a_few_of_a_long_queue(self) -> None:
        configuration = make_configuration(self.folder)
        world = self.make_world(factory=replace(configuration.factory, agents=1))
        worker = world.join()
        for number in range(60):
            world.request(f"r{number:02d}")
        world.run()
        job = worker.claim()[0]
        worker.finish(job, output={"status": "blocked", "question": "which one?"})
        looked_at = 0
        while count := world.cycles.run():
            looked_at += count
        self.assertEqual(len(worker.claim()), 1)
        self.assertLess(looked_at, 12)

    def test_requests_in_one_area_are_built_one_at_a_time(self) -> None:
        world = self.make_world()
        worker = world.join()
        for name in ("one", "two"):
            world.request(name, areas=["checkout"])
        world.request("apart", areas=["search"])
        world.run()
        self.assertEqual(
            sorted(job["spec"]["subject"] for job in worker.claim()), ["request/apart", "request/one"]
        )
        reason = world.ask("GET", "requests/two/explain")["items"][-1]["reason"]
        self.assertIn("overlaps", reason)

    def test_quota_pauses_the_account_and_the_request_goes_on_elsewhere(self) -> None:
        accounts = {
            name: Account(name, "provider-a", "", ("machine-a",), 30, True)
            for name in ("account-a", "account-b")
        }
        world = self.make_world(accounts=accounts)
        worker = world.join()
        world.request("cart")
        world.run()
        job = worker.claim()[0]
        worker.finish(job, "quota", not_before_s=3600, session="talk-1")
        world.now += 61
        worker.sync()
        world.run()
        again = worker.claim()[0]["spec"]
        self.assertNotEqual(again["account"], job["spec"]["account"])
        self.assertEqual(again["session"], "")
        outcomes = " ".join(item["outcome"] for item in world.ask("GET", "requests/cart/explain")["items"])
        self.assertIn(f"switched from {job['spec']['account']}", outcomes)

    def test_provider_limit_is_shared_by_its_accounts(self) -> None:
        accounts = {
            name: Account(name, "provider-a", "", ("machine-a",), 30, True)
            for name in ("account-a", "account-b")
        }
        world = self.make_world(
            accounts=accounts, providers={"provider-a": Provider("provider-a", "events", ("model-large",), 2)}
        )
        worker = world.join()
        for number in range(5):
            world.request(f"r{number}")
        world.run()
        self.assertEqual(len(worker.claim()), 2)


if __name__ == "__main__":
    unittest.main()

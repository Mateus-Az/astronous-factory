"""Behavior of the finding rules: proof, duplicates, confirmation, rounds, opinions, reviewers. No process runs here."""

import itertools
import json
import random
import time
import unittest
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from astronous.common.errors import AdapterError, ConfigError
from astronous.quality.findings import (
    Case,
    Change,
    Question,
    Review,
    Run,
    Tools,
    build_settings,
    plan_reviews,
    settle,
)
from astronous.quality.findings.errors import FindingError, ProofError
from astronous.quality.findings.history import History
from astronous.quality.findings.model import Finding, Item, Outcome
from astronous.quality.findings.proof import contains, read_proof
from astronous.quality.roles import load_config

COMMIT, BASE = "a" * 40, "b" * 40
COMMAND = "python check.py"
ROLES = load_config(None, {"ASTRONOUS_HOME": "/nonexistent"})
REQUIREMENT = "# Cart\n- The total includes the shipping cost.\n- Is fast\n"
RULE = "AGENTS.md: Errors are never swallowed."
FAILURE = Run("failed", "exit 1\nAssertionError: 5 != 4")
CODE = "\n".join(f"line {number}" for number in range(1, 101))


def finding(**changes: Any) -> dict[str, Any]:
    return {
        "severity": "high",
        "reach": "default",
        "axis": "test",
        "file": "cart.py",
        "line": 10,
        "problem": "the total ignores the shipping cost",
        "fix": "add it",
        "anchor_kind": "reproduction",
        "anchor": COMMAND,
        "false_delivery": False,
    } | changes


def review(
    *findings: dict[str, Any], role: str = "code", provider: str = "provider-a", **changes: Any
) -> Review:
    blocking = any(item.get("severity") == "high" for item in findings)
    answer = {
        "verdict": "CHANGES" if blocking else "APPROVE",
        "summary": "checked",
        "reviewed_sha": COMMIT,
        "findings": list(findings),
    }
    return Review(role, provider, json.dumps(answer | changes))


@dataclass
class FakeTree:
    files: dict[str, str] = field(
        default_factory=lambda: {"cart.py": CODE, "AGENTS.md": "- Errors are never swallowed."}
    )
    runs: dict[str, Run] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def read(self, path: str) -> str | None:
        return self.files.get(path)

    def run(self, argv: Sequence[str]) -> Run:
        self.calls.append(" ".join(argv))
        return self.runs.get(" ".join(argv), Run("passed", ""))


@dataclass
class FakeAdviser:
    answers: list[str]
    questions: list[Question] = field(default_factory=list)

    def ask(self, question: Question) -> str:
        self.questions.append(question)
        if not self.answers:
            raise AdapterError("no capacity")
        return self.answers.pop(0)


class World:
    """One commit that changes lines 8 to 12 of cart.py."""

    def __init__(self, **settings: Any) -> None:
        self.settings = build_settings(settings)
        self.change = Change(COMMIT, BASE, {"cart.py": ((8, 12),)}, 5)
        self.tip = FakeTree(runs={COMMAND: FAILURE})
        self.base = FakeTree()
        self.adviser: FakeAdviser | None = None
        self.risk = "low"
        self.now = 0.0
        self.history = History()

    def settle(self, *reviews: Review) -> Outcome:
        tools = Tools(self.tip, self.base, ROLES, self.adviser, lambda: self.now)
        case = Case("R1", self.risk, REQUIREMENT, self.change, reviews)
        return settle(case, self.history, self.settings, tools)

    def only(self, *reviews: Review) -> Item:
        (item,) = self.settle(*reviews).items
        return item


class ProofTest(unittest.TestCase):
    def test_a_finding_without_proof_is_refused_and_nothing_runs(self) -> None:
        world = World()
        for missing in ({"anchor": ""}, {"anchor_kind": ""}, {"anchor_kind": "opinion"}, {"anchor": None}):
            outcome = world.settle(review(finding(**missing)))
            self.assertEqual(outcome.items[0].status, "refused")
            self.assertEqual(outcome.verdict, "APPROVE")
        self.assertEqual(world.tip.calls, [])

    def test_one_finding_without_proof_does_not_take_the_others_with_it(self) -> None:
        outcome = World().settle(review(finding(anchor=""), finding()))
        self.assertEqual([item.status for item in outcome.items], ["confirmed", "refused"])

    def test_a_command_is_one_program_and_never_a_shell_line(self) -> None:
        for anchor in ("a | b", "a && b", "a > b", "X=1 a", "a 'b", "``"):
            with self.subTest(anchor), self.assertRaises(ProofError):
                read_proof(make_finding(anchor=anchor))
        self.assertEqual(
            read_proof(make_finding(anchor="`env X=1 a 'b c'`")).argv, ("env", "X=1", "a", "b c")
        )

    def test_a_rule_needs_its_file_inside_the_project(self) -> None:
        for anchor in ("never swallow", "/etc/rules: text here", "../a.md: text here", "AGENTS.md:"):
            with self.subTest(anchor), self.assertRaises(ProofError):
                read_proof(make_finding(anchor_kind="rule", anchor=anchor))
        self.assertEqual(
            read_proof(make_finding(anchor_kind="rule", anchor="docs/a.md:12: be kind")).quote, "be kind"
        )

    def test_a_quote_ignores_marks_but_a_short_one_must_be_a_whole_line(self) -> None:
        self.assertTrue(contains("The **total** includes\n  the cost", "the total includes the cost", 12))
        self.assertTrue(contains(REQUIREMENT, "is fast", 12))
        self.assertFalse(contains(REQUIREMENT, "the", 12))
        self.assertFalse(contains(REQUIREMENT, "", 12))

    def test_a_review_that_breaks_its_contract_is_not_settled(self) -> None:
        bad = [
            Review("code", "provider-a", "looks fine"),
            review(finding(problem="")),
            review(reviewed_sha="c" * 40),
            review(findings="many"),
            review(role="builder"),
        ]
        for item in bad:
            with self.subTest(item.raw), self.assertRaises(FindingError):
                World().settle(item)
        with self.assertRaises(FindingError):
            World().settle()
        with self.assertRaises(FindingError):
            World().settle(review(), review())


class ConfirmationTest(unittest.TestCase):
    def test_a_command_that_fails_only_on_the_change_is_confirmed(self) -> None:
        outcome = World().settle(review(finding()))
        self.assertEqual((outcome.verdict, outcome.items[0].status), ("CHANGES", "confirmed"))
        (sent,) = outcome.to_dict()["for_builder"]
        self.assertEqual(sent["problem"], "the total ignores the shipping cost")
        self.assertEqual(sent["proof_result"], "the command fails: AssertionError: 5 != 4")

    def test_a_command_that_passes_rejects_the_finding(self) -> None:
        world = World()
        world.tip.runs = {}
        outcome = world.settle(review(finding()))
        self.assertEqual((outcome.verdict, outcome.items[0].status), ("APPROVE", "rejected"))
        self.assertEqual(outcome.to_dict()["for_builder"], [])

    def test_a_command_nobody_could_run_is_a_doubt_not_an_approval(self) -> None:
        world = World()
        world.tip.runs = {COMMAND: Run("unknown", "not found")}
        outcome = world.settle(review(finding()))
        self.assertEqual((outcome.verdict, outcome.items[0].status), ("DOUBT", "inconclusive"))

    def test_a_forbidden_command_is_refused(self) -> None:
        world = World()
        world.tip.runs = {COMMAND: Run("forbidden", "rule delete")}
        self.assertEqual(world.only(review(finding())).status, "refused")

    def test_the_same_failure_on_the_base_does_not_block(self) -> None:
        world = World()
        world.base.runs = {COMMAND: FAILURE}
        outcome = world.settle(review(finding()))
        self.assertEqual((outcome.verdict, outcome.items[0].status), ("APPROVE", "preexisting"))

    def test_another_failure_on_the_base_still_blocks(self) -> None:
        world = World()
        world.base.runs = {COMMAND: Run("failed", "exit 1\nImportError")}
        self.assertEqual(world.settle(review(finding())).verdict, "CHANGES")

    def test_an_old_problem_blocks_when_the_change_makes_it_reachable(self) -> None:
        world = World()
        world.base.runs = {COMMAND: FAILURE}
        self.assertEqual(world.only(review(finding(reached_from="cart.py:9"))).status, "confirmed")
        for claim in ("cart.py:40", "other.py:9", "cart.py", "cart.py:0", "cart.py:x", ":"):
            with self.subTest(claim):
                self.assertEqual(world.only(review(finding(reached_from=claim))).status, "preexisting")

    def test_an_old_problem_the_request_promised_to_fix_still_blocks(self) -> None:
        world = World()
        world.base.runs = {COMMAND: FAILURE}
        for promised in ({"axis": "criterion"}, {"false_delivery": True}):
            with self.subTest(promised):
                self.assertEqual(world.only(review(finding(**promised))).status, "confirmed")

    def test_a_requirement_quote_is_read_again(self) -> None:
        quote = finding(anchor_kind="criterion", anchor="The total includes the shipping cost")
        self.assertEqual(World().only(review(quote)).status, "confirmed")
        self.assertEqual(
            World().only(review(quote | {"anchor": "The total includes a discount"})).status, "rejected"
        )

    def test_a_rule_is_read_in_its_file_even_when_the_change_deletes_it(self) -> None:
        world = World()
        world.tip.files["AGENTS.md"] = ""
        self.assertEqual(world.only(review(finding(anchor_kind="rule", anchor=RULE))).status, "confirmed")
        world.base.files["AGENTS.md"] = ""
        item = world.only(review(finding(anchor_kind="rule", anchor=RULE)))
        self.assertEqual(
            (item.status, item.reason), ("rejected", "AGENTS.md does not contain the quoted text")
        )

    def test_a_rule_broken_far_from_the_change_is_preexisting(self) -> None:
        for line, status in ((15, "confirmed"), (5, "confirmed"), (16, "preexisting"), (4, "preexisting")):
            with self.subTest(line):
                item = World().only(review(finding(anchor_kind="rule", anchor=RULE, line=line)))
                self.assertEqual(item.status, status)

    def test_every_changed_place_counts_and_line_zero_is_the_whole_file(self) -> None:
        world = World()
        world.change = replace(world.change, files={"cart.py": ((8, 12), (60, 60))})
        fields = ("file", "seen", "task_defect", "other_defect", "delivery_proof")
        images = [dict.fromkeys(fields, "page.png")]
        for line in (10, 60, 0):
            with self.subTest(line):
                broken = finding(anchor_kind="rule", anchor=RULE, line=line)
                item = world.only(review(broken, role="image", images=images))
                self.assertEqual(item.status, "confirmed")

    def test_a_place_that_does_not_exist_rejects_the_finding(self) -> None:
        missing = {
            "gone.py is not in this commit": {"file": "gone.py"},
            "cart.py has 100 lines, not 101": {"line": 101},
        }
        for reason, place in missing.items():
            item = World().only(review(finding(anchor_kind="rule", anchor=RULE, **place)))
            self.assertEqual((item.status, item.reason), ("rejected", reason))
        world = World()
        world.change = replace(world.change, files={"cart.py": ((100, 100),)})
        last = review(finding(anchor_kind="rule", anchor=RULE, line=100))
        self.assertEqual(world.only(last).status, "confirmed")

    def test_no_command_starts_after_the_time_of_the_round(self) -> None:
        world = World(total_timeout_s=10)
        world.tip.runs = {}
        times = itertools.count(0, 6)
        tools = Tools(world.tip, world.base, ROLES, None, lambda: float(next(times)))
        reviews = (
            review(finding(anchor="a", line=1), finding(anchor="b", line=50), finding(anchor="c", line=90)),
        )
        outcome = settle(Case("R1", "low", "", world.change, reviews), History(), world.settings, tools)
        self.assertEqual(world.tip.calls, ["a"])
        self.assertEqual(outcome.verdict, "DOUBT")


class DuplicateTest(unittest.TestCase):
    def test_two_reviewers_with_the_same_problem_make_one_item(self) -> None:
        world = World()
        item = world.only(
            review(finding()), review(finding(line=60, problem="sum is wrong"), provider="provider-b")
        )
        self.assertEqual([member.status for member in item.members], ["confirmed", "joined"])
        self.assertEqual(world.tip.calls, [COMMAND])

    def test_near_findings_join_by_words_and_distant_or_different_ones_do_not(self) -> None:
        def count(**changes: Any) -> int:
            other = review(finding(anchor="b", **changes), provider="provider-b")
            return len(World().settle(review(finding()), other).items)

        self.assertEqual(count(line=13, problem="total ignores the shipping cost here"), 1)
        self.assertEqual(count(line=14), 2)
        self.assertEqual(count(file="other.py"), 2)
        self.assertEqual(count(problem="a name is unclear"), 2)

    def test_a_duplicate_with_a_good_proof_saves_one_with_a_bad_proof(self) -> None:
        item = World().only(review(finding(anchor="a bad one")), review(finding(), provider="provider-b"))
        self.assertEqual((item.status, item.blocking), ("confirmed", True))
        self.assertEqual(sorted(member.status for member in item.members), ["confirmed", "rejected"])

    def test_one_blocking_copy_nobody_could_check_makes_the_confirmed_problem_block(self) -> None:
        world = World()
        world.tip.runs["tool"] = Run("unknown", "not found")
        minor = review(finding(severity="medium"), provider="provider-b")
        self.assertEqual(world.settle(review(finding(anchor="tool")), minor).verdict, "CHANGES")

    def test_a_turned_down_blocking_copy_does_not_make_a_minor_problem_block(self) -> None:
        minor = review(finding(severity="medium"), provider="provider-b")
        outcome = World().settle(review(finding(anchor="a bad one")), minor)
        self.assertEqual((outcome.items[0].status, outcome.items[0].blocking), ("confirmed", False))
        self.assertEqual(outcome.verdict, "APPROVE")

    def test_any_order_of_reviews_and_findings_gives_the_same_outcome(self) -> None:
        shuffler = random.Random(7)
        findings = [finding(line=line, anchor=f"check {line % 9}") for line in range(1, 25)]
        groups = {"provider-a": findings[:8], "provider-b": findings[8:16], "provider-c": findings[16:]}
        outcomes = set()
        for _ in range(12):
            names = shuffler.sample(sorted(groups), 3)
            reviews = [review(*shuffler.sample(groups[name], 8), provider=name) for name in names]
            world = World()
            world.tip.runs = {f"check {number}": FAILURE for number in range(0, 9, 2)}
            outcomes.add(json.dumps(world.settle(*reviews).to_dict()))
        self.assertEqual(len(outcomes), 1)

    def test_a_round_of_four_hundred_findings_is_settled_in_seconds(self) -> None:
        world = World(max_findings=400)
        reviews = [
            review(
                *(
                    finding(line=line, anchor=f"check {name} {line}", problem=f"p{name} {line}")
                    for line in range(1, 9)
                ),
                provider=f"provider-{name}",
            )
            for name in range(50)
        ]
        started = time.perf_counter()
        outcome = world.settle(*reviews)
        self.assertLess(time.perf_counter() - started, 5)
        self.assertEqual(sum(len(item.members) for item in outcome.items), 400)

    def test_too_many_findings_are_refused_as_a_whole(self) -> None:
        with self.assertRaises(FindingError):
            World(max_findings=1).settle(review(finding(), finding()))


class RoundsTest(unittest.TestCase):
    def after(self, world: World, *outcomes: Outcome, answered: Sequence[str] = ()) -> World:
        rounds = [
            json.loads(json.dumps(replace(outcome, commit=f"old-{number}").to_dict()))
            for number, outcome in enumerate(outcomes)
        ]
        world.history = History(rounds, frozenset(answered))
        return world

    def test_the_third_identical_failure_goes_to_a_person(self) -> None:
        first = World().settle(review(finding()))
        again = review(finding(line=70, problem="still wrong"))
        self.assertEqual(self.after(World(), first).settle(again).verdict, "CHANGES")
        outcome = self.after(World(), first, first).settle(again)
        self.assertEqual((outcome.verdict, outcome.items[0].status), ("DOUBT", "person"))
        self.assertEqual(outcome.to_dict()["for_builder"], [])

    def test_only_the_same_finding_that_stood_counts_as_a_failure(self) -> None:
        rule = finding(anchor_kind="rule", anchor=RULE)
        other_rule = "AGENTS.md: Names say what a thing is."
        passing = World()
        passing.tip.runs = {}
        earlier = {
            "another command": World().settle(review(finding(anchor="check 2"))),
            "turned down": passing.settle(review(finding())),
            "minor": World().settle(review(finding(severity="medium"))),
        }
        for name, outcome in earlier.items():
            with self.subTest(name):
                world = self.after(World(), outcome, outcome, outcome)
                self.assertEqual(world.settle(review(finding())).verdict, "CHANGES")
        world = World()
        world.tip.files["AGENTS.md"] += "\n- Names say what a thing is.\n"
        first = world.settle(review(rule | {"anchor": other_rule}))
        self.assertEqual(self.after(world, first, first).settle(review(rule)).verdict, "CHANGES")
        self.assertEqual(
            self.after(world, first, first).settle(review(rule | {"anchor": other_rule})).verdict, "DOUBT"
        )

    def test_a_finding_is_known_again_by_any_of_its_duplicates(self) -> None:
        both = World().settle(review(finding()), review(finding(anchor="check 2"), provider="provider-b"))
        self.assertEqual(self.after(World(), both, both).settle(review(finding())).verdict, "DOUBT")

    def test_the_same_commit_settled_twice_counts_once(self) -> None:
        first = json.loads(json.dumps(World().settle(review(finding())).to_dict()))
        world = World()
        world.history = History([first, first])
        self.assertEqual(world.settle(review(finding())).verdict, "CHANGES")

    def test_a_minor_finding_never_calls_a_person(self) -> None:
        minor = review(finding(severity="medium"))
        first = World().settle(minor)
        self.assertEqual(self.after(World(), first, first, first).settle(minor).verdict, "APPROVE")

    def test_an_answered_finding_returns_only_with_new_evidence(self) -> None:
        quote = review(finding(anchor_kind="rule", anchor=RULE))
        for seen in (quote, review(finding())):
            evidence = World().only(seen).members[0].evidence
            world = self.after(World(), answered=[evidence])
            self.assertEqual(world.settle(seen).verdict, "APPROVE")
            self.assertEqual(world.only(seen).status, "repeated")
        world.tip.runs = {COMMAND: Run("failed", "exit 1\nanother error")}
        self.assertEqual(world.only(review(finding())).status, "confirmed")
        world.tip.files["cart.py"] = CODE.replace("line 10\n", "changed\n")
        self.assertEqual(world.only(quote).status, "confirmed")

    def test_a_finding_the_second_agent_turned_down_is_not_asked_again(self) -> None:
        quote = review(finding(anchor_kind="rule", anchor=RULE))
        world = World(advisers={"provider-b": ["ask"]})
        world.adviser = FakeAdviser(['{"verdict": "APPROVE", "reason": "it is handled"}'])
        first = world.settle(quote)
        self.assertEqual(first.items[0].status, "rejected")
        self.assertEqual(self.after(world, first).only(quote).status, "repeated")
        self.assertEqual(len(world.adviser.questions), 1)


class OpinionTest(unittest.TestCase):
    def world(self, *answers: str, **settings: Any) -> World:
        world = World(advisers={"provider-a": ["ask"], "provider-b": ["ask"]}, **settings)
        world.adviser = FakeAdviser(list(answers))
        return world

    def test_a_second_agent_confirms_a_quote_before_the_builder_sees_it(self) -> None:
        quote = review(finding(anchor_kind="rule", anchor=RULE))
        for verdict, status in (("CHANGES", "confirmed"), ("APPROVE", "rejected"), ("DOUBT", "inconclusive")):
            world = self.world(json.dumps({"verdict": verdict, "reason": "read it"}))
            item = world.only(quote)
            self.assertEqual((item.status, item.by), (status, "provider-b"))
        for unusable in ("maybe", '{"verdict": "CHANGES"}', '{"verdict": "YES", "reason": "read it"}'):
            self.assertEqual(self.world(unusable).only(quote).status, "inconclusive")
        self.assertEqual(self.world().settle(quote).verdict, "DOUBT")

    def test_a_command_or_a_minor_finding_costs_no_second_agent(self) -> None:
        world = self.world()
        world.settle(review(finding(), finding(severity="medium", anchor_kind="rule", anchor=RULE, line=12)))
        assert world.adviser
        self.assertEqual(world.adviser.questions, [])

    def test_risk_area_or_size_asks_another_provider(self) -> None:
        cases = {"high": {"cart.py": ()}, "low": {"auth/login.py": ()}}
        for risk, files in cases.items():
            world = self.world(review().raw)
            world.risk, world.change = risk, replace(world.change, files=files)
            outcome = world.settle(review())
            assert outcome.second_opinion and world.adviser
            self.assertEqual(outcome.second_opinion.provider, "provider-b")
            self.assertEqual(world.adviser.questions[0].purpose, "review")
        world = self.world(review().raw)
        world.change = replace(world.change, changed_lines=799)
        self.assertIsNone(world.settle(review()).second_opinion)
        world.change = replace(world.change, changed_lines=800)
        self.assertIsNotNone(world.settle(review()).second_opinion)

    def test_disagreement_is_recorded_and_evidence_settles_it(self) -> None:
        world = self.world(review(finding()).raw)
        world.risk = "high"
        outcome = world.settle(review())
        self.assertEqual(outcome.verdict, "CHANGES")
        (found,) = outcome.disagreements
        self.assertEqual(found.verdicts, {"provider-a": "APPROVE", "provider-b": "CHANGES"})
        self.assertEqual(found.settled, "CHANGES")

    def test_a_missing_second_opinion_is_a_doubt_unless_none_is_configured(self) -> None:
        for answers in ((), ("nothing useful",)):
            world = self.world(*answers)
            world.risk = "high"
            self.assertEqual(world.settle(review()).verdict, "DOUBT")
        alone = World()
        alone.risk = "high"
        outcome = alone.settle(review())
        assert outcome.second_opinion
        self.assertEqual(outcome.verdict, "APPROVE")
        self.assertIn("not asked", outcome.second_opinion.reason)

    def test_an_opinion_that_came_with_the_reviews_is_not_asked_again(self) -> None:
        world = self.world()
        world.risk = "high"
        self.assertEqual(world.settle(review(), review(provider="provider-b")).verdict, "APPROVE")

    def test_only_the_role_of_the_rule_counts_as_a_second_opinion(self) -> None:
        world = self.world(review().raw)
        world.risk = "high"
        outcome = world.settle(review(), review(role="network", provider="provider-b"))
        assert outcome.second_opinion
        self.assertEqual(outcome.second_opinion.reason, "asked by this round")
        self.assertEqual(outcome.second_opinion.provider, "provider-b")
        self.assertEqual(outcome.disagreements, ())

    def test_advisers_without_a_way_to_ask_are_not_an_error(self) -> None:
        world = self.world()
        world.risk, world.adviser = "high", None
        self.assertEqual(world.settle(review()).verdict, "APPROVE")

    def test_a_reviewer_in_doubt_keeps_the_round_open(self) -> None:
        self.assertEqual(World().settle(review(verdict="DOUBT")).verdict, "DOUBT")


class ReviewersTest(unittest.TestCase):
    def plan(self, files: Sequence[str], risk: str = "low", **settings: Any) -> dict[str, dict[str, str]]:
        plan = plan_reviews(build_settings(settings), ROLES, risk, files, 1)
        return {
            "needed": {choice.role: choice.reason for choice in plan.needed},
            "skipped": {choice.role: choice.reason for choice in plan.skipped},
        }

    def test_the_changed_files_choose_the_reviewers_and_a_skip_says_why(self) -> None:
        plan = self.plan(["src/cart.py", "web/page.css"])
        self.assertEqual(plan["needed"], {"code": "src/cart.py changed", "image": "web/page.css changed"})
        self.assertEqual(plan["skipped"], {"network": "none of the 2 changed files is of its kind"})
        self.assertEqual(self.plan(["web/page.css", "src/cart.py"]), plan)

    def test_text_alone_needs_no_code_review_unless_the_risk_is_high(self) -> None:
        self.assertEqual(self.plan(["README.md"])["needed"], {})
        self.assertEqual(self.plan(["README.md"], "high")["needed"], {"code": "risk high"})

    def test_what_is_not_known_is_reviewed(self) -> None:
        self.assertEqual(set(self.plan([])["needed"]), {"code", "image", "network"})
        self.assertIn("image", self.plan(["a.py"], reviewers={"image": None})["needed"])

    def test_a_wrong_role_or_risk_is_an_error(self) -> None:
        with self.assertRaises(FindingError):
            self.plan(["a"], reviewers={"codes": {"files": ["*"]}})
        with self.assertRaises(FindingError):
            self.plan(["a"], risk="huge")

    def test_wrong_settings_are_named(self) -> None:
        wrong: list[dict[str, Any]] = [
            {"person": 3},
            {"person_after": 0},
            {"person_after": True},
            {"run_timeout_s": "60"},
            {"run_timeout_s": float("nan")},
            {"confirm_quotes": "yes"},
            {"advisers": {"provider-b": "ask me"}},
            {"advisers": []},
            {"second_opinion": {"risk": ["high"]}},
            {"second_opinion": {"risks": ["huge"]}},
            {"reviewers": {"code": {"paths": []}}},
        ]
        for overrides in wrong:
            with self.subTest(overrides), self.assertRaises(ConfigError):
                build_settings(overrides)


def make_finding(**changes: Any) -> Finding:
    values = finding(**changes)
    return Finding(reviewer="code", provider="provider-a", **values)

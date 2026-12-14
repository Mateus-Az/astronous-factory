"""The proposal: every line has a reason and a confidence; only what was not found is asked."""

import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

import yaml

from astronous.interface.onboarding import Answers, detect, load_catalog, propose, render_fragment, scan
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.propose import Capacity, slug
from tests.unit import onboarding_world as world

CATALOG = load_catalog()


def proposal_of(*layers: Mapping[str, str], answers: Answers | None = None, capacity: Capacity | None = None):  # type: ignore[no-untyped-def]
    with tempfile.TemporaryDirectory() as temporary:
        root = world.make_project(Path(temporary, "Web Shop"), *layers)
        facts = scan(root, CATALOG.signals.ignore_dirs, CATALOG.readable_patterns())
    return propose(detect(facts, CATALOG), answers or Answers(repository="ssh://git.example/x.git"), capacity)


def fragment_data(proposal) -> dict:  # type: ignore[no-untyped-def, type-arg]
    return yaml.safe_load(render_fragment(proposal))


class ProposeTest(unittest.TestCase):
    def test_the_fragment_is_valid_yaml_with_a_project_and_its_gates(self) -> None:
        proposal = proposal_of(world.NODE, world.RISKY)
        data = fragment_data(proposal)
        self.assertEqual(proposal.project, "web-shop")
        self.assertEqual(set(data["gates"]), {"web-shop-fast", "web-shop-tests"})
        self.assertEqual(data["gates"]["web-shop-tests"]["steps"]["test"], ["npm", "run", "test"])
        self.assertEqual(data["projects"]["web-shop"]["gates"]["gate"], "web-shop-fast")
        self.assertEqual(data["projects"]["web-shop"]["profiles"]["migrations"]["areas"], ["db/migrate/**"])

    def test_every_configuration_line_carries_a_reason_and_a_confidence(self) -> None:
        text = render_fragment(proposal_of(world.NODE, world.RISKY))
        lines = [line for line in text.splitlines() if not line.startswith("#") and not line.endswith(":")]
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"  # .+( \(confidence \d\.\d\d\))?$", line)
            if ": " in line.split("  # ")[0]:
                self.assertRegex(line, r"\(confidence \d\.\d\d\)$", line)

    def test_nothing_is_asked_when_everything_was_found(self) -> None:
        self.assertEqual(
            proposal_of(world.NODE, answers=Answers(repository="ssh://git.example/x.git")).questions, ()
        )

    def test_only_what_was_not_found_is_asked(self) -> None:
        proposal = proposal_of({"notes.txt": "x"}, answers=Answers())
        self.assertEqual([question.key for question in proposal.questions], ["repository", "test"])
        self.assertFalse(proposal.complete)
        only_test = proposal_of({"notes.txt": "x"}, answers=Answers(repository="ssh://git.example/x.git"))
        self.assertEqual([question.flag for question in only_test.questions], ["--test"])

    def test_answers_by_flag_replace_what_was_detected_and_close_the_question(self) -> None:
        answers = Answers(
            name="shop",
            base="origin/trunk",
            commands={"test": ("make", "verify")},
            repository="ssh://git.example/x.git",
        )
        proposal = proposal_of(world.NODE, answers=answers)
        data = fragment_data(proposal)
        self.assertEqual(data["gates"]["shop-tests"]["steps"], {"test": ["make", "verify"]})
        self.assertEqual(data["projects"]["shop"]["base"], "origin/trunk")
        self.assertTrue(proposal.complete)
        self.assertIn("your answer (confidence 1.00)", render_fragment(proposal))

    def test_a_project_without_build_or_lint_runs_the_tests_for_every_job(self) -> None:
        data = fragment_data(proposal_of({"Makefile": "test:\n\ttrue\n"}))
        self.assertEqual(
            data["projects"]["web-shop"]["gates"],
            {"gate": "web-shop-tests", "tests": "web-shop-tests", "evidence": "web-shop-tests"},
        )
        self.assertNotIn("web-shop-fast", data["gates"])

    def test_native_projects_build_before_they_test(self) -> None:
        steps = fragment_data(proposal_of(world.CPP))["gates"]["web-shop-tests"]["steps"]
        self.assertEqual(list(steps), ["configure", "build", "test"])

    def test_monorepo_steps_have_one_name_per_component(self) -> None:
        steps = fragment_data(proposal_of(world.MONOREPO))["gates"]["web-shop-tests"]["steps"]
        self.assertEqual(len(steps), len(set(steps)))
        self.assertIn("go-services-billing-test", steps)

    def test_gate_resources_never_exceed_the_machine(self) -> None:
        proposal = proposal_of(world.CPP, capacity=Capacity(cpu=2, memory_gb=3))
        self.assertEqual(
            fragment_data(proposal)["gates"]["web-shop-tests"]["uses"], {"cpu": 2, "memory": "3GB"}
        )

    def test_base_is_the_current_branch_when_known_and_a_low_confidence_default_when_not(self) -> None:
        self.assertIn(
            "origin/main  # no branch found; the usual default (confidence 0.30)",
            render_fragment(proposal_of(world.NODE)),
        )

    def test_same_input_gives_the_same_text(self) -> None:
        self.assertEqual(
            render_fragment(proposal_of(world.MONOREPO, world.RISKY)),
            render_fragment(proposal_of(world.MONOREPO, world.RISKY)),
        )

    def test_a_bad_name_is_refused_with_the_rule(self) -> None:
        with self.assertRaisesRegex(OnboardingError, "letters, digits"):
            proposal_of(world.NODE, answers=Answers(name="bad name!"))

    def test_slug_makes_a_valid_name(self) -> None:
        self.assertEqual(slug("My App_v2!"), "my-app_v2")
        self.assertEqual(slug("***"), "project")

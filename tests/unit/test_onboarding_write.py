"""Writing the configuration: only after validation, never replacing, safe against a crash and a second writer."""

import multiprocessing
import stat
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from astronous.common.errors import ConfigError
from astronous.interface.onboarding import Answers, add_to_file, detect, load_catalog, propose, scan
from astronous.interface.onboarding.errors import OnboardingError
from astronous.interface.onboarding.proposal import Proposal
from astronous.interface.onboarding.write import CANDIDATE, Machine, merge
from tests.unit import onboarding_world as world

CATALOG = load_catalog()
MACHINE = Machine(cpu=4, memory_gb=8)


def proposal_in(root: Path, name: str) -> Proposal:
    project = world.make_project(root / name, world.NODE, world.RISKY)
    facts = scan(project, CATALOG.signals.ignore_dirs, CATALOG.readable_patterns())
    return propose(detect(facts, CATALOG), Answers(name=name, repository=f"ssh://git.example/{name}.git"))


def _add_in_process(config: str, root: str, name: str) -> None:
    add_to_file(Path(config), proposal_in(Path(root), name), MACHINE, world.lenient_validator)


class WriteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.config = self.root / "home" / "astronous.yaml"

    def add(self, name: str) -> None:
        add_to_file(self.config, proposal_in(self.root, name), MACHINE, world.lenient_validator)

    def projects(self) -> dict[str, object]:
        return yaml.safe_load(self.config.read_text())["projects"]

    def test_a_new_file_is_complete_and_its_secrets_are_private(self) -> None:
        self.add("shop")
        data = yaml.safe_load(self.config.read_text())
        self.assertEqual(data["version"], 1)
        self.assertFalse(data["accounts"]["account-a"]["enabled"])
        self.assertIn("shop", data["projects"])
        for name in ("worker", "operator"):
            secret_path = self.config.parent / "secrets" / name
            self.assertTrue(secret_path.read_text(encoding="utf-8").strip())
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(secret_path.stat().st_mode), 0o600)

    def test_a_second_project_is_added_and_the_first_stays_untouched(self) -> None:
        self.add("shop")
        before = self.config.read_text()
        self.add("blog")
        after = self.config.read_text()
        self.assertEqual(set(self.projects()), {"shop", "blog"})
        remaining = iter(after.splitlines())
        self.assertTrue(
            all(line in remaining for line in before.splitlines()),
            "a line of the first file was lost or moved",
        )
        self.assertEqual(after.count("version: 1"), 1)

    def test_a_comment_of_the_person_survives_the_merge(self) -> None:
        self.add("shop")
        self.config.write_text("# my own note\n" + self.config.read_text())
        self.add("blog")
        self.assertTrue(self.config.read_text().startswith("# my own note\n"))

    def test_an_existing_project_is_never_replaced(self) -> None:
        self.add("shop")
        before = self.config.read_text()
        with self.assertRaisesRegex(OnboardingError, "already exists; choose another name"):
            self.add("shop")
        self.assertEqual(self.config.read_text(), before)

    def test_a_refused_result_writes_nothing_and_leaves_no_candidate(self) -> None:
        def refuse(path: Path) -> None:
            raise ConfigError("projects.shop: the real validator says no")

        with self.assertRaisesRegex(OnboardingError, "nothing was written"):
            add_to_file(self.config, proposal_in(self.root, "shop"), MACHINE, refuse)
        self.assertFalse(self.config.exists())
        self.assertFalse((self.config.parent / CANDIDATE).exists())

    def test_a_crash_while_validating_leaves_the_old_file_and_no_candidate(self) -> None:
        self.add("shop")
        before = self.config.read_text()

        def crash(path: Path) -> None:
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            add_to_file(self.config, proposal_in(self.root, "blog"), MACHINE, crash)
        self.assertEqual(self.config.read_text(), before)
        self.assertFalse((self.config.parent / CANDIDATE).exists())

    def test_a_section_written_on_one_line_is_refused_with_the_fix(self) -> None:
        proposal = proposal_in(self.root, "shop")
        with self.assertRaisesRegex(OnboardingError, "write it as a block"):
            merge("version: 1\nprojects: {}\n", proposal)

    def test_a_missing_section_is_added_at_the_end(self) -> None:
        merged = merge("version: 1\n", proposal_in(self.root, "shop"))
        self.assertEqual(set(yaml.safe_load(merged)), {"version", "gates", "projects"})

    def test_a_section_followed_by_other_keys_gets_the_project_inside_it(self) -> None:
        text = "version: 1\nprojects:\n  old: {repository: x}\n# next\nmachines: {}\n"
        data = yaml.safe_load(merge(text, proposal_in(self.root, "shop")))
        self.assertEqual(set(data["projects"]), {"old", "shop"})
        self.assertEqual(data["machines"], {})

    def test_two_processes_adding_at_once_both_end_up_in_the_file(self) -> None:
        context = multiprocessing.get_context("spawn" if sys.platform == "win32" else "fork")
        workers = [
            context.Process(target=_add_in_process, args=(str(self.config), str(self.root), f"proj{i}"))
            for i in range(6)
        ]
        for process in workers:
            process.start()
        for process in workers:
            process.join(60)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(set(self.projects()), {f"proj{i}" for i in range(6)})

    def test_the_real_validator_finds_nothing_wrong_in_what_onboarding_wrote(self) -> None:
        self.add("shop")
        world.lenient_validator(self.config)

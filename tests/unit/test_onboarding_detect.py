"""What onboarding recognises in a project, and that it recognises it the same way in any order."""

import random
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from astronous.interface.onboarding import detect, load_catalog, scan
from astronous.interface.onboarding.glob import matches
from astronous.interface.onboarding.model import Findings
from tests.unit import onboarding_world as world

CATALOG = load_catalog()


def findings_of(*layers: Mapping[str, str], target: str = "posix") -> Findings:
    with tempfile.TemporaryDirectory() as temporary:
        root = world.make_project(Path(temporary, "sample"), *layers)
        facts = scan(root, CATALOG.signals.ignore_dirs, CATALOG.readable_patterns())
    return detect(facts, CATALOG, target=target)


def argv_of(found: Findings, stack: str, kind: str, directory: str = ".") -> tuple[str, ...]:
    for component in found.components:
        if component.stack == stack and component.directory == directory:
            return next(command.argv for command in component.commands if command.kind == kind)
    raise AssertionError(f"no {kind} command for {stack} in {directory}")


class GlobTest(unittest.TestCase):
    def test_star_stays_in_one_folder_and_double_star_crosses_folders(self) -> None:
        self.assertTrue(matches("*.sln", "App.sln"))
        self.assertFalse(matches("*.sln", "a/App.sln"))
        self.assertTrue(matches("**/migrate/**", "db/migrate/1.sql"))
        self.assertTrue(matches("**/test_*.py", "test_a.py"))
        self.assertTrue(matches("[Mm]akefile", "makefile"))
        self.assertFalse(matches("a.b", "aXb"))


class StackTest(unittest.TestCase):
    def test_python_gets_pytest_and_ruff_from_its_configuration(self) -> None:
        found = findings_of(world.PYTHON)
        self.assertEqual(argv_of(found, "python", "test"), ("python3", "-m", "pytest", "."))
        self.assertEqual(argv_of(found, "python", "lint"), ("ruff", "check", "."))
        self.assertEqual(found.languages[0][0], "Python")

    def test_node_commands_come_from_the_scripts_the_project_defines(self) -> None:
        found = findings_of(world.NODE)
        self.assertEqual(argv_of(found, "node", "test"), ("npm", "run", "test"))
        self.assertEqual(found.components[0].manager, "npm")

    def test_node_package_manager_follows_the_lock_file(self) -> None:
        without_lock = {k: v for k, v in world.NODE.items() if k != "package-lock.json"}
        self.assertEqual(findings_of(without_lock).components[0].manager, "npm")
        found = findings_of(without_lock, {"pnpm-lock.yaml": ""})
        self.assertEqual(argv_of(found, "node", "build"), ("pnpm", "run", "build"))
        self.assertEqual(
            argv_of(findings_of(without_lock, {"yarn.lock": ""}), "node", "test"), ("yarn", "run", "test")
        )

    def test_node_without_a_script_has_no_command_for_it_and_says_so(self) -> None:
        found = findings_of({"package.json": '{"scripts": {"test": "x"}}'})
        component = found.components[0]
        self.assertEqual(component.missing, ("build", "lint"))

    def test_other_stacks_each_give_their_usual_commands(self) -> None:
        self.assertEqual(argv_of(findings_of(world.GO), "go", "test"), ("go", "-C", ".", "test", "./..."))
        self.assertEqual(argv_of(findings_of(world.RUST), "rust", "build")[:2], ("cargo", "build"))
        self.assertEqual(
            argv_of(findings_of(world.JAVA_GRADLE), "java", "test"), ("./gradlew", "-p", ".", "test")
        )
        self.assertEqual(argv_of(findings_of(world.DOTNET), "dotnet", "test")[:2], ("dotnet", "test"))
        self.assertEqual(argv_of(findings_of(world.CPP), "cpp", "test")[0], "ctest")
        self.assertEqual(argv_of(findings_of(world.CPP), "cpp", "configure")[0], "cmake")

    def test_a_wrapper_at_the_root_is_used_instead_of_the_system_tool(self) -> None:
        maven = findings_of(world.JAVA_MAVEN)
        self.assertEqual(
            argv_of(maven, "java", "build"),
            ("./mvnw", "-B", "-q", "-f", "./pom.xml", "-DskipTests", "package"),
        )
        self.assertEqual(argv_of(maven, "java", "test"), ("./mvnw", "-B", "-f", "./pom.xml", "test"))
        self.assertIn("ships mvnw", maven.components[0].commands[0].reason)
        gradle = findings_of(world.JAVA_GRADLE)
        self.assertIn("ships gradlew", gradle.components[0].commands[0].reason)
        without_wrapper = {name: text for name, text in world.JAVA_MAVEN.items() if name != "mvnw"}
        self.assertEqual(argv_of(findings_of(without_wrapper), "java", "build")[:1], ("mvn",))

    def test_without_a_wrapper_the_system_tool_is_proposed_as_before(self) -> None:
        self.assertEqual(argv_of(findings_of({"pom.xml": "<project/>\n"}), "java", "build")[0], "mvn")
        without_wrapper = {name: text for name, text in world.JAVA_GRADLE.items() if name != "gradlew"}
        self.assertEqual(argv_of(findings_of(without_wrapper), "java", "test"), ("gradle", "-p", ".", "test"))

    def test_game_project_is_recognised_with_a_note_about_pictures(self) -> None:
        found = findings_of(world.GAME)
        self.assertEqual(found.components[0].stack, "game")
        self.assertIn("graphics card", found.components[0].note or "")
        self.assertEqual(found.components[0].missing, ("build", "test"))

    def test_unknown_project_uses_its_makefile_and_finds_nothing_else(self) -> None:
        found = findings_of(world.MAKE_ONLY)
        self.assertEqual(argv_of(found, "unknown", "test"), ("make", "-C", ".", "test"))

    def test_project_with_nothing_recognisable_has_no_component(self) -> None:
        found = findings_of({"notes.txt": "hello"})
        self.assertEqual(found.components, ())

    def test_fallback_does_not_hide_a_real_stack_in_the_same_folder(self) -> None:
        found = findings_of(world.PYTHON, world.MAKE_ONLY)
        self.assertEqual([c.stack for c in found.components], ["python"])

    def test_windows_proposes_python_and_windows_wrappers_and_powershell_scripts(self) -> None:
        py = findings_of(world.PYTHON, target="windows")
        self.assertEqual(argv_of(py, "python", "test"), ("python", "-m", "pytest", "."))
        gradle = findings_of(world.JAVA_GRADLE, {"gradlew.bat": "@echo off\r\n"}, target="windows")
        self.assertEqual(argv_of(gradle, "java", "test"), ("./gradlew.bat", "-p", ".", "test"))
        gradle_posix_only = findings_of(world.JAVA_GRADLE, target="windows")
        self.assertEqual(argv_of(gradle_posix_only, "java", "test"), ("gradle", "-p", ".", "test"))
        maven = findings_of(world.JAVA_MAVEN, {"mvnw.cmd": "@echo off\r\n"}, target="windows")
        self.assertEqual(argv_of(maven, "java", "test"), ("./mvnw.cmd", "-B", "-f", "./pom.xml", "test"))
        ps = findings_of({"scripts/check.ps1": "Write-Output ok\n"}, target="windows")
        self.assertEqual(
            argv_of(ps, "unknown", "test"),
            ("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "./scripts/check.ps1"),
        )


class MonorepoTest(unittest.TestCase):
    def test_workspace_members_are_covered_by_their_root_but_other_stacks_are_found(self) -> None:
        found = findings_of(world.MONOREPO)
        places = [(c.stack, c.directory) for c in found.components]
        self.assertEqual(places[0], ("node", "."))
        self.assertIn(("go", "services/billing"), places)
        self.assertIn(("python", "tools/report"), places)
        self.assertNotIn(("node", "packages/ui"), places)

    def test_without_a_workspace_declaration_each_package_is_its_own_component(self) -> None:
        layers = {
            "a/package.json": '{"scripts": {"test": "x"}}',
            "b/package.json": '{"scripts": {"test": "y"}}',
        }
        found = findings_of(layers)
        self.assertEqual([c.directory for c in found.components], ["a", "b"])
        self.assertEqual(argv_of(found, "node", "test", "a"), ("npm", "--prefix", "a", "run", "test"))

    def test_nested_components_use_their_directory_in_every_command(self) -> None:
        found = findings_of(world.MONOREPO)
        self.assertEqual(
            argv_of(found, "go", "test", "services/billing"),
            ("go", "-C", "services/billing", "test", "./..."),
        )


class SignalTest(unittest.TestCase):
    def test_risky_areas_ci_and_agent_instructions_are_found(self) -> None:
        found = findings_of(world.PYTHON, world.RISKY)
        by_name = {signal.name: signal for signal in found.signals}
        self.assertIn("db/migrate/001_users.sql", by_name["migrations"].paths)
        self.assertEqual(by_name["secrets"].paths, (".env",))
        self.assertEqual(by_name["deployment"].paths, ("Dockerfile",))
        self.assertIn("github-actions", by_name)
        self.assertEqual(by_name["agent-instructions"].paths, ("AGENTS.md",))

    def test_size_label_follows_the_number_of_files(self) -> None:
        many = {f"src/f{i}.py": "" for i in range(CATALOG.signals.small_files + 1)}
        self.assertEqual(findings_of(world.PYTHON).size.label, "small")
        self.assertEqual(findings_of(many).size.label, "medium")


class DeterminismTest(unittest.TestCase):
    def test_same_facts_in_any_order_give_the_same_findings(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = world.make_project(Path(temporary, "sample"), world.MONOREPO, world.RISKY, world.NODE)
            facts = scan(root, CATALOG.signals.ignore_dirs, CATALOG.readable_patterns())
        expected = detect(facts, CATALOG)
        rng = random.Random(7)
        for _ in range(5):
            names = list(facts.files)
            rng.shuffle(names)
            shuffled = replace(
                facts,
                files=frozenset(names),
                texts=dict(rng.sample(sorted(facts.texts.items()), len(facts.texts))),
            )
            stacks = list(CATALOG.stacks)
            rng.shuffle(stacks)
            self.assertEqual(detect(shuffled, replace(CATALOG, stacks=tuple(stacks))), expected)

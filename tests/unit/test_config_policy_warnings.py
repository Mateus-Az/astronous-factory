"""Loading warns about what the model policy decides and the rest of the file would silently drop."""

import subprocess
import unittest

from astronous.config import load
from tests.unit.test_cli_config import THREE_PROJECTS, ConfigurationTest
from tests.unit.test_cli_home import make_home


class ModelPolicyWarningTest(ConfigurationTest):
    """What the model policy decides and the rest of the file would silently drop."""

    def warnings(self, before: str, after: str) -> str:
        self.assertIn(before, THREE_PROJECTS)
        found = load(make_home(self.home, THREE_PROJECTS.replace(before, after, 1))).warnings
        for line in found:
            self.assertRegex(line, r"^astronous\.yaml:\d+: ")
        return "\n".join(found)

    def test_command_without_effort_or_model_is_warned_about(self) -> None:
        found = self.warnings('--model, "{model}", --effort, "{effort}"]', "--effort, medium]")
        self.assertIn("adapters.agent-events.start: does not name {model} and {effort}", found)

    def test_bundled_matrix_without_its_providers_is_warned_about(self) -> None:
        found = self.warnings("models: [model-large, model-small]", "models: [model-x]")
        self.assertIn(
            "providers: the bundled model policy's defaults: provider provider-a does not list the model "
            "model-large",
            found,
        )
        self.assertIn("no cell for the role builder names a configured provider and model", found)
        self.assertIn("no cell for the role reviewer", found)

    def test_cell_and_rule_that_name_nothing_configured_are_warned_about(self) -> None:
        cell = "{provider: provider-z, model: model-z, effort: low}"
        found = self.warnings(
            "{provider_priority: [provider-a, provider-b]}",
            f"{{defaults: {{'*': {{low: {cell}, medium: {cell}, high: {cell}}}}}, "
            "required: [{id: strong, force: {model: model-z}}]}",
        )
        self.assertIn("rules.model_policy.defaults.*.low: provider provider-z is not configured", found)
        self.assertIn("rules.model_policy.required: no provider lists the model model-z", found)

    def test_ladder_that_mixes_providers_is_warned_about(self) -> None:
        found = self.warnings(
            "{provider_priority: [provider-a, provider-b]}",
            "{ladders: {effort: [low, high], model: [model-small, model-b]}}",
        )
        self.assertIn(
            "rules.model_policy.ladders.model: a retry climbs from model-small to model-b, which provider-a "
            "does not list",
            found,
        )

    def test_placeholder_given_through_the_environment_reaches_the_command(self) -> None:
        found = self.warnings('--effort, "{effort}"]\n    resume', "--effort, medium]\n    resume")
        self.assertIn("adapters.agent-events.start: does not name {effort}", found)
        found = self.warnings(
            '--effort, "{effort}"]\n    resume: [agent-cli, resume, "{session}", --json, "--model={model}", '
            '"--effort={effort}"]\n    input: stdin\n    environment: {AGENT_CLI_HOME: "{account_home}"}',
            '--effort, medium]\n    resume: [agent-cli, resume, "{session}", --json, "--model={model}", '
            '"--effort={effort}"]\n    input: stdin\n    environment: {EFFORT: "{effort}"}',
        )
        self.assertNotIn("adapters.agent-events.start", found)


class ProfileAreaWarningTest(ConfigurationTest):
    """A profile area that names no file of a repository on this disk would leave every request at `default`."""

    def test_an_area_that_matches_no_file_is_named_and_one_that_matches_is_not(self) -> None:
        shop = self.home / "shop"
        (shop / "src" / "ui").mkdir(parents=True)
        (shop / "src" / "ui" / "form.ts").write_text("", encoding="utf-8")
        subprocess.run(["git", "-C", str(shop), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(shop), "add", "."], check=True)
        text = THREE_PROJECTS.replace(
            "repository: ssh://git.example/web-shop.git", f"repository: {shop}"
        ).replace('server: {areas: ["src/server/**"]}', 'server: {areas: ["nowhere/**"]}')
        found = "\n".join(load(make_home(self.home, text)).warnings)
        self.assertIn("projects.web-shop.profiles.server.areas: 'nowhere/**' matches no file", found)
        self.assertNotIn("projects.web-shop.profiles.ui.areas", found)


if __name__ == "__main__":
    unittest.main()

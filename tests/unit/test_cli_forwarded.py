"""Commands that belong to a module: they reach it with its own options, help and exit code."""

import unittest
from unittest import mock

from astronous.cli.forwarded import FORWARDED
from tests.unit.test_cli_home import CommandTest


class ForwardedTest(CommandTest):
    def test_a_rule_added_with_the_command_is_listed_by_it(self) -> None:
        code, _, _ = self.run_command("rules", "add", "Round once, at the end.", "--name", "totals")
        self.assertEqual(code, 0)
        self.assertIn("totals", self.run_command("skills", "list")[1])
        self.assertTrue((self.home / "rulebook" / "rules" / "totals.md").is_file())

    def test_a_new_home_and_a_project_folder_give_a_valid_configuration(self) -> None:
        self.assertIn("astronous add", self.run_command("init")[1])
        project = self.home.parent / "web-shop"
        project.mkdir()
        (project / "Makefile").write_text("test:\n\t@echo tests pass\n")
        repository = ("--repository", "ssh://git.example/web-shop.git")
        code, text, _ = self.run_command("add", str(project), *repository, "--yes")
        self.assertEqual(code, 0)
        self.assertIn(f"astronous check {project}", text)
        self.assertEqual(self.run_command("validate")[0], 0)

    def test_every_forwarded_command_has_a_module_with_its_own_help(self) -> None:
        for name in FORWARDED:
            with self.subTest(name):
                code, text, _ = self.run_command(name, "--help")
                self.assertEqual(code, 0)
                self.assertIn("usage:", text)

    def test_exit_code_of_the_module_is_the_one_of_the_command(self) -> None:
        with mock.patch("astronous.interface.panel.cli.main", return_value=7) as panel:
            self.assertEqual(self.run_command("panel", "link")[0], 7)
        panel.assert_called_once_with(["link"])


if __name__ == "__main__":
    unittest.main()

"""What must not change a precheck: Git configuration, inherited variables, odd paths, links and a moving tree."""

import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.quality.precheck import (
    Outcome,
    Request,
    config,
    is_current,
    load_config,
    main,
    registry,
    run,
    runner,
)
from astronous.quality.precheck.changes import parse_patch
from astronous.quality.precheck.context import Context
from astronous.quality.precheck.git import Git
from astronous.quality.precheck.model import Check
from tests.unit import test_precheck as shared
from tests.unit.programs_world import NOT_UTF8, possible, python

MARKER = "x\n<<<<<<< ours\n"


class GitConfigurationTest(shared.RepoTestCase):
    def test_diff_options_of_the_user_do_not_hide_a_change(self) -> None:
        self.write("notes.md", MARKER)
        for key, value in {
            "diff.noprefix": "true",
            "diff.mnemonicPrefix": "true",
            "diff.external": "true",
            "color.ui": "always",
        }.items():
            option = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": key, "GIT_CONFIG_VALUE_0": value}
            with self.subTest(key=key), mock.patch.dict(os.environ, option):
                self.assertIn("conflict_marker: notes.md:2", self.check().summary)

    def test_variables_inherited_from_a_hook_do_not_redirect_the_check(self) -> None:
        other = self.scratch / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        self.write("notes.md", MARKER)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            self.assertEqual(self.states(self.check()), {"conflict_marker": "rejected"})

    def test_program_named_in_the_settings_of_the_repository_never_runs(self) -> None:
        program, trace = self.scratch / "watch", self.scratch / "ran"
        program.write_text(f"#!/bin/sh\ntouch '{trace.as_posix()}'\n", newline="\n")
        program.chmod(0o755)
        self.git("config", "core.fsmonitor", program.as_posix())
        self.write("notes.md", MARKER)
        self.assertEqual(self.states(self.check()), {"conflict_marker": "rejected"})
        self.assertFalse(trace.exists())

    def test_git_that_hangs_is_an_error_and_not_an_endless_check(self) -> None:
        """A `git` that only starts the real one, as on Windows, hangs with it and holds the pipes."""
        starter = (
            "import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(20)'])"
        )
        limits = replace(self.config.limits, git_timeout_s=1.0)
        real = Git._command
        for stage, hangs in (("rev-parse", "rev-parse"), ("diff", "-U0")):

            def command(git: Git, arguments: tuple[str, ...], hangs: str = hangs) -> list[str]:
                return python(starter) if hangs in arguments else real(git, arguments)

            with self.subTest(stage=stage), mock.patch.object(Git, "_command", command):
                started = time.monotonic()
                verdict = run(
                    Request(str(self.root), "base"), replace(self.config, limits=limits), lambda: 0.0
                )
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(verdict.outcome, Outcome.ERROR)
                self.assertIn("1 s", verdict.summary)
                self.assertIn(stage, verdict.summary)


class OddPathTest(shared.RepoTestCase):
    def test_rules_see_paths_that_git_would_quote(self) -> None:
        for name in possible(
            ".claude/ü'b.md",
            '.claude/a"b.md',
            ".claude/a\\b.md",
            ".claude/a\tb.md",
            ".claude/a\nb.md",
            ".claude/a b",
        ):
            with self.subTest(name=name):
                self.write(name, "one\n")
                self.commit("tracked")
                self.git("branch", "-f", "base", "HEAD")
                self.write(name, MARKER)
                self.assertEqual(
                    self.states(self.check()), {"protected_file": "rejected", "conflict_marker": "rejected"}
                )

    @unittest.skipIf(sys.platform == "win32", "reason: Windows keeps names as text, never outside UTF-8")
    def test_name_that_is_not_utf8_is_checked_stamped_and_printed(self) -> None:
        self.write(NOT_UTF8, MARKER)
        verdict = self.check()
        self.assertEqual(self.states(verdict), {"conflict_marker": "rejected"})
        json.dumps(verdict.to_dict(), ensure_ascii=False).encode()
        self.write(NOT_UTF8, "repaired\n")
        self.assertFalse(is_current(verdict.to_dict(), self.root, self.config))

    def test_quoted_path_with_space_is_not_missed_in_diff_rules(self) -> None:
        path = possible('tests/test "quoted".py', "tests/test 'quoted' ü.py")[0]
        self.write(path, "assert True\n")
        self.commit("add quoted path")
        self.git("branch", "-f", "base", "HEAD")
        self.write(path, "assert True\ntest.only('a')\n")
        self.commit("focus test")
        self.assertEqual(self.states(self.check()), {"focused_test": "rejected"})


class LineTest(shared.RepoTestCase):
    def test_line_numbers_count_line_feeds_only(self) -> None:
        text = "one\ftwo three\rfour\x85\n<<<<<<< ours\n"
        self.write("new.txt", text)
        self.assertIn("conflict_marker: new.txt:2:", self.check().summary)
        self.commit("tracked")
        self.assertIn("conflict_marker: new.txt:2:", self.check().summary)
        self.assertIn("conflict_marker: new.txt:2:", self.check(full=True).summary)

    def test_carriage_return_inside_a_line_does_not_end_the_file_early(self) -> None:
        self.write("tests/a.spec.js", "x\rdiff --git a/y b/y\nit.only('x');\n")
        self.commit("tracked")
        self.assertEqual(self.states(self.check()), {"focused_test": "rejected"})

    def test_windows_line_ends_do_not_hide_a_marker(self) -> None:
        self.write("notes.md", "x\r\n|||||||\r\n")
        self.commit("tracked")
        self.assertEqual(self.states(self.check()), {"conflict_marker": "rejected"})

    def test_patch_names_a_file_that_git_quotes(self) -> None:
        patch = ['diff --git "a/x" "b/x"', '--- "a/x\\303\\274\\"\\t.txt"', '+++ "b/x\\303\\274\\"\\t.txt"']
        self.assertEqual(
            parse_patch([*patch, "@@ -0,0 +1 @@", "+new"], 100).added, {'xü"\t.txt': [(1, "new")]}
        )


class LinkTest(shared.RepoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.outside = self.scratch / "outside"
        self.outside.mkdir()

    def link(self, path: str, target: Path) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).symlink_to(target)

    def test_text_behind_a_link_is_never_read_or_shown(self) -> None:
        (self.outside / "private.txt").write_text("GPL private words\n")
        (self.root / "THIRD_PARTY_NOTICES.md").unlink()
        self.link("THIRD_PARTY_NOTICES.md", self.outside / "private.txt")
        self.assertNotIn("private words", self.check(full=True).summary)

    def test_text_behind_a_linked_directory_is_never_read(self) -> None:
        (self.root / "config").rename(self.outside / "config")
        self.link("config", self.outside / "config")
        (self.outside / "config/main_catalog_a.inc").write_text("SETTING(private, 1)\nSETTING(private, 2)\n")
        self.assertNotIn("private", self.check(full=True).summary)

    def test_declaration_seen_through_a_link_is_not_declared_twice(self) -> None:
        self.link("config/other_catalog_b.inc", Path("main_catalog_a.inc"))
        self.assertEqual(self.states(self.check()), {})

    def test_asset_that_is_a_link_is_refused_because_its_content_is_not_in_the_commit(self) -> None:
        (self.outside / "a.txt").write_text("a")
        entry = {"sha256": shared.digest(b"a"), "license": "MIT"}
        self.write("assets.yaml", json.dumps({"allowed_licenses": ["MIT"], "files": {"assets/a.txt": entry}}))
        self.link("assets/a.txt", self.outside / "a.txt")
        self.assertIn("assets/a.txt: asset refused: it is a link", self.check().summary)

    def test_link_pointed_elsewhere_makes_the_verdict_stale(self) -> None:
        for name in ("one", "two"):
            (self.outside / name).write_text("same")
        self.link("shortcut", self.outside / "one")
        stored = self.check().to_dict()
        (self.root / "shortcut").unlink()
        self.link("shortcut", self.outside / "two")
        self.assertFalse(is_current(stored, self.root, self.config))

    def test_symlink_loop_asset_and_broken_symlink_manifest_are_refused(self) -> None:
        self.write("assets.yaml", json.dumps({"allowed_licenses": ["MIT"], "files": {}}))
        self.link("assets/loop.bin", Path("loop.bin"))
        self.assertIn("assets/loop.bin: asset refused: it is a link", self.check().summary)
        (self.root / "assets/loop.bin").unlink()
        (self.root / "assets.yaml").unlink()
        self.link("assets.yaml", self.outside / "missing.yaml")
        self.write("assets/unlisted.bin", "data")
        self.assertIn("assets.yaml: the manifest is a link", self.check().summary)


class FolderTest(shared.RepoTestCase):
    def test_folder_inside_the_worktree_gives_the_verdict_of_the_whole(self) -> None:
        self.write("config/new.txt", MARKER)
        whole = self.check()
        inside = run(Request(str(self.root / "config"), "base"), self.config, lambda: 0.0)
        self.assertEqual(self.states(whole), {"conflict_marker": "rejected"})
        self.assertEqual(inside, whole)


class MovingTreeTest(shared.RepoTestCase):
    def test_file_edited_while_the_rules_run_leaves_a_stale_verdict(self) -> None:
        def edit(context: Context) -> list[Check]:
            self.write("notes.md", MARKER)
            return []

        self.write("notes.md", "first edit\n")
        with mock.patch.object(runner, "RULES", (*runner.RULES, edit)):
            verdict = self.check()
        self.assertEqual(verdict.outcome, Outcome.APPROVED)
        self.assertFalse(is_current(verdict.to_dict(), self.root, self.config))


class RegistryNameTest(shared.RepoTestCase):
    def test_repeated_name_with_punctuation_is_the_branchs_problem(self) -> None:
        options = {"registries": [{"name": "jobs", "files": ["*.jobs"], "declaration": r"^job ([\w.-]+)"}]}
        path = self.scratch / "jobs.yaml"
        path.write_text(json.dumps(options))
        self.config = load_config(path)
        self.write("a.jobs", "job web-shop.build\n")
        self.commit("first")
        self.git("branch", "-f", "base", "HEAD")
        self.write("b.jobs", "job web-shop.build\n")
        self.assertEqual(self.states(self.check()), {"duplicate_declaration": "rejected"})
        self.write("b.jobs", "job web-shop.build\n")
        self.commit("debt")
        self.git("branch", "-f", "base", "HEAD")
        self.write("c.jobs", "job web-shop.build-all\n")
        self.assertEqual(self.states(self.check()), {"inherited_declaration": "warning"})

    def test_deleting_a_registry_file_rejects_stale_reference_entries(self) -> None:
        self.write("config/extra_catalog_b.inc", "SETTING(gamma, 3)\n")
        self.write("config/reference.txt", shared.REFERENCE + "gamma\t3\n")
        self.commit("add gamma")
        self.git("branch", "-f", "base", "HEAD")
        (self.root / "config/extra_catalog_b.inc").unlink()
        self.commit("delete gamma file")
        self.assertEqual(self.states(self.check()), {"reference_mismatch": "rejected"})
        (self.root / "config/main_catalog_a.inc").unlink()
        self.commit("delete last catalog file")
        self.assertEqual(self.states(self.check()), {"reference_mismatch": "rejected"})


class ManifestTest(shared.RepoTestCase):
    def refused(self, manifest: object) -> str:
        self.write("assets.yaml", json.dumps(manifest))
        self.write("assets/a.txt", "a")
        return self.check().summary

    def test_empty_manifest_accepts_no_asset(self) -> None:
        self.assertIn("no entry", self.refused({}))

    def test_manifest_deleted_by_the_change_is_reported(self) -> None:
        self.write("assets.yaml", "allowed_licenses: [MIT]\n")
        self.commit("manifest")
        self.git("branch", "-f", "base", "HEAD")
        (self.root / "assets.yaml").unlink()
        self.assertIn("license_integrity: assets.yaml", self.check().summary)

    def test_manifest_of_the_wrong_shape_is_a_rejection_that_names_the_key(self) -> None:
        for manifest in (
            {"files": ["assets/a.txt"]},
            {"allowed_licenses": "MIT"},
            {"forbidden_hashes": "ab"},
        ):
            with self.subTest(manifest=manifest):
                self.assertIn(f"`{next(iter(manifest))}` must be", self.refused(manifest))


class ConfigShapeTest(unittest.TestCase):
    def test_value_of_the_wrong_type_is_refused_instead_of_switching_a_rule_off(self) -> None:
        for section, value in {
            "guards.protected": "AGENTS.md",
            "guards.focused": "only",
            "guards.assertion": ["a"],
            "limits.max_file_bytes": "1MB",
            "limits.ignored_globs": [3],
            "layout.push_constant_limit": True,
            "licenses.manifest": ["a"],
            "base_candidates": "main",
            "registries": {"name": "x"},
            "mirrors": [{"when": ["a"], "require": "unit"}],
        }.items():
            name, _, key = section.partition(".")
            options = {name: {key: value} if key else value}
            with self.subTest(section=section), self.assertRaisesRegex(ConfigError, name):
                self.load(options)

    def test_declaration_without_a_group_is_refused(self) -> None:
        registry = {"name": "jobs", "files": ["*"], "declaration": "^job"}
        for options in ({"registries": [registry]}, {"tests": {"declaration": "^test"}}):
            with self.subTest(options=options), self.assertRaisesRegex(ConfigError, "one group"):
                self.load(options)

    def load(self, options: object) -> config.Config:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "precheck.yaml"
            path.write_text(json.dumps(options))
            return load_config(path)


class ExitCodeTest(shared.RepoTestCase):
    def exit_code(self, *arguments: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main([str(self.root), "--base", "base", *arguments], {"ASTRONOUS_HOME": str(self.scratch)})

    def test_verdict_that_cannot_be_stored_is_not_called_a_rejection(self) -> None:
        self.assertEqual(self.exit_code("--output", str(self.root)), 2)

    def test_test_list_that_is_not_a_list_is_refused(self) -> None:
        listing = self.scratch / "tests.yaml"
        for content in ("unit", "5", "tests: unit"):
            listing.write_text(content)
            with self.subTest(content=content):
                self.assertEqual(self.exit_code("--tests", f"@{listing}"), 2)


class ScaleTest(unittest.TestCase):
    def test_test_names_are_looked_up_without_reading_every_source_per_name(self) -> None:
        declaration = load_config().tests.declaration
        names = [f"shop-test-{number}" for number in range(2_000)]
        text = "\n".join(f"add_test(NAME {name} COMMAND run)" for name in names)
        sources = [text] * 20
        shuffled = random.Random(3).sample(names, len(names))
        started = time.process_time()
        absent, only_text = runner.selection.classify_requested(
            frozenset([*shuffled, "x"]), sources, declaration
        )
        self.assertEqual((absent, only_text), (["x"], []))
        self.assertLess(time.process_time() - started, 1.5)

    def test_file_full_of_declarations_or_of_unclosed_comments_is_read_once(self) -> None:
        settings = shared.config_for_tests().registries[0]
        for title, text, expected in (
            ("declarations", "SETTING(name, 1)\n" * 40_000, 40_000),
            ("unclosed comments", "src/* glob\n" * 15_000, 0),
        ):
            with self.subTest(title=title):
                started = time.process_time()
                self.assertEqual(len(registry.declarations_in("a.inc", text, settings)), expected)
                self.assertLess(time.process_time() - started, 1.5)


if __name__ == "__main__":
    unittest.main()

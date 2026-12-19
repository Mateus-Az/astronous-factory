"""Behavior of the precheck: pure rules as data in and findings out, then whole runs on temporary repositories."""

import contextlib
import hashlib
import io
import json
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.quality.precheck import (
    Outcome,
    Request,
    globs,
    is_current,
    layout,
    licenses,
    load_config,
    main,
    registry,
    run,
    selection,
    text,
)
from astronous.quality.precheck.changes import parse_patch
from astronous.quality.precheck.config import Config
from astronous.quality.precheck.model import Item
from astronous.quality.precheck.stamp import compute_stamp

USER_CONFIG = """
registries:
  - name: settings
    files: ["config/*_catalog_*.inc"]
    declaration: '^SETTING\\w*\\(\\s*(\\w+)\\s*,'
    reference: config/reference.txt
limits:
  ignored_globs: ["vendor/**"]
layout:
  push_constant_limit: 64
mirrors:
  - when: ["shaders/**", "src/*layout*.hpp"]
    require: [shader-contracts]
licenses:
  manifest: assets.yaml
tests:
  sources: ["CMakeLists.txt"]
"""
CATALOG = "SETTING(alpha, 1)\nSETTING(beta, 2)\n"
REFERENCE = "# names\nalpha\t1\nbeta\t2\n"
CMAKE = "add_test(NAME shader-contracts COMMAND a)\nadd_test(NAME other COMMAND b)\nmacro(declare_it n)\nendmacro()\n"
BASE_FILES = {
    "config/main_catalog_a.inc": CATALOG,
    "config/reference.txt": REFERENCE,
    "CMakeLists.txt": CMAKE,
    "shaders/sky.frag": "void main() {}\n",
    "src/sky_layout.hpp": "struct Sky { float a; };\n",
    "tests/other_test.cpp": "CHECK(a);\nCHECK(b);\n",
    "THIRD_PARTY_NOTICES.md": "| lib | MIT |\n",
    "AGENTS.md": "rules\n",
    "notes.md": "plain\n",
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_CONFIG: Config | None = None


def config_for_tests() -> Config:
    global _CONFIG
    if _CONFIG is None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "precheck.yaml"
            path.write_text(USER_CONFIG)
            _CONFIG = load_config(path)
    return _CONFIG


class GlobsTest(unittest.TestCase):
    def test_double_star_crosses_folders_and_single_star_does_not(self) -> None:
        self.assertTrue(globs.matches("a/b/c.frag", ["**/*.frag"]))
        self.assertTrue(globs.matches("c.frag", ["**/*.frag"]))
        self.assertFalse(globs.matches("a/b.frag", ["*.frag"]))
        self.assertTrue(globs.matches(".claude/x/y.json", [".claude/**"]))


class TextTest(unittest.TestCase):
    def test_comment_removal_keeps_line_numbers_and_strings(self) -> None:
        source = 'a // x\n/* one\ntwo */ b\n"// not a comment"\n'
        clean = text.strip_comments(source)
        self.assertEqual(clean.count("\n"), source.count("\n"))
        self.assertNotIn("one", clean)
        self.assertIn('"// not a comment"', clean)


class RegistryRulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = config_for_tests().registries[0]

    def test_second_declaration_points_at_the_first(self) -> None:
        found = registry.declarations_in(
            "a.inc", "SETTING(x, 1)\nSETTING(y, 1)\nSETTING(x, 2)\n", self.registry
        )
        found += registry.declarations_in("b.inc", "SETTING(y, 3)\n", self.registry)
        items = registry.repeated_declarations(found)
        self.assertEqual([(i.path, i.line, i.subject) for i in items], [("a.inc", 3, "x"), ("b.inc", 1, "y")])
        self.assertIn("a.inc:1", items[0].detail)

    def test_commented_declaration_is_not_a_declaration(self) -> None:
        source = "SETTING(x, 1)\n// SETTING(x, 2)\n/* SETTING(x, 3)\nSETTING(x, 4) */\n"
        self.assertEqual(len(registry.declarations_in("a.inc", source, self.registry)), 1)

    def test_reference_is_compared_in_both_directions_and_for_repeats(self) -> None:
        listed = ["alpha", "ghost", "alpha"]
        items = registry.reference_mismatches({"alpha", "beta"}, listed, "ref.txt")
        self.assertEqual(
            sorted((i.subject, i.detail.split(" ", 1)[1]) for i in items),
            [
                ("alpha", "is listed more than once in the reference"),
                ("beta", "is declared but missing from the reference"),
                ("ghost", "is in the reference but not declared"),
            ],
        )

    def test_reference_result_does_not_depend_on_order(self) -> None:
        listed = ["a", "b", "b", "c"]
        expected = registry.reference_mismatches({"a", "d"}, listed, "r")
        shuffled = random.Random(7).sample(listed, len(listed))
        self.assertEqual(registry.reference_mismatches({"d", "a"}, shuffled, "r"), expected)

    def test_reference_names_skip_comments_and_blank_lines(self) -> None:
        names = registry.reference_names("# h\n\nalpha\t1\nbeta 2\n", self.registry.reference_name)
        self.assertEqual(names, ["alpha", "beta"])

    def test_reference_entry_pattern_can_skip_a_header_line(self) -> None:
        entry = re.compile(r"^(?!count\t)([^\s#]\S*)", re.MULTILINE)
        self.assertEqual(registry.reference_names("count\t2\nalpha\t1\n", entry), ["alpha"])

    def test_untouched_names_are_inherited_and_touched_names_are_not(self) -> None:
        items = [Item("a", "d", 1, "old"), Item("a", "d", 2, "new")]
        own, old = registry.split_inherited(items, {"new"})
        self.assertEqual([i.subject for i in own], ["new"])
        self.assertEqual([(i.subject, i.inherited) for i in old], [("old", True)])


class LayoutRulesTest(unittest.TestCase):
    def test_binding_used_twice_in_one_shader_is_reported_on_the_second_line(self) -> None:
        source = "layout(set=0, binding=1) uniform sampler2D a;\nlayout(binding=1) uniform sampler2D b;\n"
        items = layout.layout_problems("s.frag", source, 128)
        self.assertEqual([(i.line, "binding=1" in i.detail) for i in items], [(2, True)])

    def test_same_binding_in_different_branches_of_an_if_is_allowed(self) -> None:
        source = (
            "#if A\nlayout(binding=1) uniform A a;\n#elif B\nlayout(binding=1) uniform B b;\n"
            "#else\nlayout(binding=1) uniform C c;\n#endif\n"
        )
        self.assertEqual(layout.layout_problems("s.frag", source, 128), [])

    def test_commented_binding_does_not_count(self) -> None:
        source = "// layout(binding=1) uniform A a;\nlayout(binding=1) uniform B b;\n"
        self.assertEqual(layout.layout_problems("s.frag", source, 128), [])

    def test_push_constant_block_over_the_limit_is_reported_with_its_size(self) -> None:
        source = "layout(push_constant) uniform P { vec4 a[20]; } p;\n"
        items = layout.layout_problems("s.comp", source, 128)
        self.assertEqual(len(items), 1)
        self.assertIn("320 bytes", items[0].detail)
        self.assertEqual(layout.layout_problems("s.comp", source, 320), [])

    def test_block_size_follows_std430_alignment(self) -> None:
        self.assertEqual(layout.block_bytes("mat4 m; mat4 n; uvec2 x"), 136)
        self.assertEqual(layout.block_bytes("float a; vec4 b"), 32)
        self.assertEqual(layout.block_bytes("vec3 points[2]"), 32)
        self.assertEqual(layout.block_bytes("mat2x3 transform"), 32)
        self.assertIsNone(layout.block_bytes("Custom thing"))

    def test_same_binding_number_in_another_set_is_a_different_slot(self) -> None:
        source = "layout(set=0, binding=1) uniform A a;\nlayout(set=1, binding=1) uniform B b;\n"
        self.assertEqual(layout.layout_problems("s.frag", source, 128), [])

    def test_binding_reused_inside_nested_ifdef_is_rejected(self) -> None:
        source = (
            "layout(set=0, binding=1) uniform A a;\n"
            "#ifdef EXTRA\n"
            "layout(set=0, binding=1) uniform B b;\n"
            "#endif\n"
        )
        items = layout.layout_problems("s.frag", source, 128)
        self.assertEqual([(item.line, "binding=1" in item.detail) for item in items], [(3, True)])


class SelectionRulesTest(unittest.TestCase):
    MIRRORS = config_for_tests().mirrors

    def test_required_tests_name_the_changed_file_that_requires_them(self) -> None:
        required = selection.required_by_mirrors(self.MIRRORS, ["notes.md", "shaders/sky.frag"])
        self.assertEqual(required, {"shader-contracts": "shaders/sky.frag"})

    def test_required_tests_do_not_depend_on_the_order_of_changed_files(self) -> None:
        changed = ["shaders/a.frag", "notes.md", "src/x_layout.hpp"]
        expected = selection.required_by_mirrors(self.MIRRORS, sorted(changed))
        for seed in range(5):
            shuffled = random.Random(seed).sample(changed, len(changed))
            self.assertEqual(set(selection.required_by_mirrors(self.MIRRORS, shuffled)), set(expected))

    def test_missing_test_is_reported_only_when_a_selection_was_given(self) -> None:
        required = {"shader-contracts": "shaders/sky.frag"}
        self.assertEqual(selection.missing_from_selection(required, None), [])
        self.assertEqual(selection.missing_from_selection(required, frozenset({"shader-contracts"})), [])
        self.assertEqual(len(selection.missing_from_selection(required, frozenset({"other"}))), 1)

    def test_requested_names_split_into_absent_and_text_only(self) -> None:
        declaration = config_for_tests().tests.declaration
        texts = [CMAKE, "macro(declare_it generated-one)\n"]
        absent, only_text = selection.classify_requested(
            frozenset({"other", "zzz", "generated-one"}), texts, declaration
        )
        self.assertEqual((absent, only_text), (["zzz"], ["generated-one"]))

    def test_a_name_inside_a_longer_name_is_not_a_mention(self) -> None:
        declaration = config_for_tests().tests.declaration
        absent, _ = selection.classify_requested(frozenset({"contracts"}), [CMAKE], declaration)
        self.assertEqual(absent, ["contracts"])


class LicenseRulesTest(unittest.TestCase):
    MANIFEST = {
        "allowed_licenses": ["MIT"],
        "forbidden_hashes": [digest(b"bad")],
        "files": {"assets/a.txt": {"sha256": digest(b"a"), "license": "MIT"}},
    }

    def refusal(self, path: str, data: bytes, manifest: dict | None = None) -> str | None:
        return licenses.asset_problem(path, digest(data), manifest or self.MANIFEST, load_config().licenses)

    def test_registered_asset_with_matching_checksum_and_license_passes(self) -> None:
        self.assertIsNone(self.refusal("assets/a.txt", b"a"))

    def test_asset_missing_from_the_manifest_is_refused(self) -> None:
        self.assertIn("no entry", self.refusal("assets/new.txt", b"a") or "")

    def test_asset_with_another_checksum_is_refused(self) -> None:
        self.assertIn("checksum differs", self.refusal("assets/a.txt", b"changed") or "")

    def test_asset_on_the_forbidden_hash_list_is_refused(self) -> None:
        self.assertIn("forbidden list", self.refusal("assets/a.txt", b"bad") or "")
        upper = {**self.MANIFEST, "forbidden_hashes": [digest(b"bad").upper()]}
        self.assertIn("forbidden list", self.refusal("assets/a.txt", b"bad", upper) or "")

    def test_uppercase_checksum_in_manifest_matches(self) -> None:
        upper = {
            **self.MANIFEST,
            "files": {"assets/a.txt": {"sha256": digest(b"a").upper(), "license": "MIT"}},
        }
        self.assertIsNone(self.refusal("assets/a.txt", b"a", upper))

    def test_asset_with_an_unlisted_license_is_refused_even_if_it_is_not_a_forbidden_one(self) -> None:
        manifest = {
            **self.MANIFEST,
            "files": {"assets/a.txt": {"sha256": digest(b"a"), "license": "Custom-EULA"}},
        }
        self.assertIn("allowed list", self.refusal("assets/a.txt", b"a", manifest) or "")

    def test_forbidden_license_is_refused_even_when_the_manifest_lists_it_as_allowed(self) -> None:
        manifest = {
            "allowed_licenses": ["GPL-3.0"],
            "files": {"assets/a.txt": {"sha256": digest(b"a"), "license": "GPL-3.0"}},
        }
        self.assertIn("forbidden", self.refusal("assets/a.txt", b"a", manifest) or "")

    def test_asset_with_a_license_outside_the_allowed_list_is_refused(self) -> None:
        manifest = {
            **self.MANIFEST,
            "files": {"assets/a.txt": {"sha256": digest(b"a"), "license": "GPL-3.0"}},
        }
        self.assertIn("allowed list", self.refusal("assets/a.txt", b"a", manifest) or "")


class PatchTest(unittest.TestCase):
    PATCH = """diff --git a/a.txt b/a.txt
index 1..2 100644
--- a/a.txt
+++ b/a.txt
@@ -2,0 +3,2 @@
+new one
+new two
@@ -9 +10,0 @@
--- removed text that looks like a header
diff --git a/gone.txt b/gone.txt
deleted file mode 100644
--- a/gone.txt
+++ /dev/null
@@ -1 +0,0 @@
-bye
"""

    def test_added_lines_carry_their_numbers_and_removed_lines_their_text(self) -> None:
        patch = parse_patch(self.PATCH.splitlines(), 10_000)
        self.assertEqual(patch.added["a.txt"], [(3, "new one"), (4, "new two")])
        self.assertEqual(patch.removed["a.txt"], ["-- removed text that looks like a header"])

    def test_removed_lines_of_a_deleted_file_stay_under_its_old_name(self) -> None:
        patch = parse_patch(self.PATCH.splitlines(), 10_000)
        self.assertEqual(patch.removed["gone.txt"], ["bye"])

    def test_a_file_over_the_size_limit_is_left_out(self) -> None:
        patch = parse_patch(self.PATCH.splitlines(), 10)
        self.assertNotIn("a.txt", patch.added)
        self.assertEqual(patch.removed["gone.txt"], ["bye"])
        removed_first = "diff --git a/big.txt b/big.txt\n--- a/big.txt\n+++ b/big.txt\n@@ -1 +1 @@\n-old\n+0123456789abcdef\n"
        big = parse_patch(removed_first.splitlines(), 10)
        self.assertEqual((big.added, big.removed), ({}, {}))


class ConfigTest(unittest.TestCase):
    def write(self, content: str) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "precheck.yaml"
        path.write_text(content)
        return path

    def test_user_value_replaces_one_key_and_keeps_the_rest_of_the_section(self) -> None:
        config = load_config(self.write("layout: {push_constant_limit: 256}\n"))
        self.assertEqual(config.layout.push_constant_limit, 256)
        self.assertIn("**/*.frag", config.layout.shader_globs)

    def test_misspelled_key_is_refused_instead_of_ignored(self) -> None:
        with self.assertRaisesRegex(ConfigError, "push_constant_limt"):
            load_config(self.write("layout: {push_constant_limt: 1}\n"))

    def test_unknown_section_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "unknown configuration key"):
            load_config(self.write("colour: red\n"))

    def test_pattern_that_does_not_compile_names_its_place(self) -> None:
        with self.assertRaisesRegex(ConfigError, "guards.assertion"):
            load_config(self.write("guards: {assertion: '('}\n"))

    def test_missing_config_file_is_an_error_not_defaults(self) -> None:
        with self.assertRaisesRegex(ConfigError, "does not exist"):
            load_config(Path("/nonexistent/precheck.yaml"))


class StampTest(unittest.TestCase):
    def test_stamp_changes_with_commit_base_and_file_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a.txt").write_text("one")
            first = compute_stamp(root, "h1", "b1", ["a.txt"])
            self.assertEqual(first, compute_stamp(root, "h1", "b1", ["a.txt"]))
            self.assertNotEqual(first, compute_stamp(root, "h2", "b1", ["a.txt"]))
            self.assertNotEqual(first, compute_stamp(root, "h1", "b2", ["a.txt"]))
            (root / "a.txt").write_text("two")
            self.assertNotEqual(first, compute_stamp(root, "h1", "b1", ["a.txt"]))


class RepoTestCase(unittest.TestCase):
    """A temporary git repository whose first commit is the base branch `base`; work happens on `main`."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        self.root = self.scratch / "work"
        self.root.mkdir()
        self.config = config_for_tests()
        self.git("init", "-q", "-b", "main")
        for path, content in BASE_FILES.items():
            self.write(path, content)
        self.commit("base")
        self.git("branch", "base")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def write(self, path: str, content: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, newline="\n")

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.org",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            message,
        )

    def check(self, tests: tuple[str, ...] | None = None, full: bool = False):  # noqa: ANN201
        return run(Request(str(self.root), "base", tests, full), self.config, lambda: 0.0)

    def states(self, verdict) -> dict[str, str]:  # noqa: ANN001
        return {check.rule: check.state.value for check in verdict.checks if check.state.value != "ok"}


class CleanChangeTest(RepoTestCase):
    def test_an_untouched_branch_is_approved_with_every_rule_listed(self) -> None:
        verdict = self.check()
        self.assertEqual((verdict.outcome, verdict.summary), (Outcome.APPROVED, "ok"))
        self.assertGreaterEqual(len(verdict.checks), 12)
        self.assertTrue(verdict.clean_tree)


class RegistryRunTest(RepoTestCase):
    def test_same_name_in_two_files_is_rejected_with_both_places(self) -> None:
        self.write("config/other_catalog_b.inc", "SETTING(alpha, 9)\n")
        verdict = self.check()
        self.assertEqual(verdict.outcome, Outcome.REJECTED)
        self.assertIn(
            "duplicate_declaration: config/other_catalog_b.inc:1: alpha is already declared at",
            verdict.summary,
        )
        self.assertIn("config/main_catalog_a.inc:1", verdict.summary)

    def test_new_name_missing_from_the_reference_is_rejected(self) -> None:
        self.write("config/main_catalog_a.inc", CATALOG + "SETTING(gamma, 3)\n")
        self.assertEqual(self.states(self.check()), {"reference_mismatch": "rejected"})

    def test_defect_already_on_the_base_only_warns(self) -> None:
        self.write("config/other_catalog_b.inc", "SETTING(alpha, 9)\n")
        self.commit("base already broken")
        self.git("branch", "-f", "base", "HEAD")
        self.write("notes.md", "unrelated change\n")
        verdict = self.check()
        self.assertEqual(verdict.outcome, Outcome.APPROVED)
        self.assertEqual(self.states(verdict), {"inherited_declaration": "warning"})
        self.assertTrue(verdict.checks[2].items[0].inherited)

    def test_touching_the_repeated_name_makes_it_the_branchs_problem(self) -> None:
        self.write("config/other_catalog_b.inc", "SETTING(alpha, 9)\n")
        self.commit("base already broken")
        self.git("branch", "-f", "base", "HEAD")
        self.write("config/other_catalog_b.inc", "SETTING(alpha, 10)\n")
        self.assertEqual(self.states(self.check()), {"duplicate_declaration": "rejected"})

    def test_name_removed_from_the_reference_is_the_branchs_problem(self) -> None:
        self.write("config/reference.txt", "# names\nalpha\t1\n")
        self.assertEqual(self.states(self.check()), {"reference_mismatch": "rejected"})


class LayoutRunTest(RepoTestCase):
    def test_changed_shader_with_a_repeated_binding_is_rejected_and_unchanged_one_is_not_read(self) -> None:
        self.write("shaders/old.frag", "layout(binding=2) uniform A a;\nlayout(binding=2) uniform B b;\n")
        self.commit("old debt")
        self.git("branch", "-f", "base", "HEAD")
        self.assertEqual(self.states(self.check()), {})
        self.write("shaders/sky.frag", "layout(binding=2) uniform A a;\nlayout(binding=2) uniform B b;\n")
        self.assertEqual(
            self.states(self.check(tests=("shader-contracts",))), {"layout_contract": "rejected"}
        )

    def test_push_constant_limit_comes_from_the_configuration(self) -> None:
        self.write("shaders/sky.frag", "layout(push_constant) uniform P { vec4 a[5]; } p;\n")
        verdict = self.check(tests=("shader-contracts",))
        self.assertIn("80 bytes; the limit is 64", verdict.summary)


class MirrorRunTest(RepoTestCase):
    def test_changed_shader_requires_its_contract_test_in_the_selection(self) -> None:
        self.write("shaders/sky.frag", "void main() { }\n")
        self.assertEqual(self.check().required_tests, ("shader-contracts",))
        self.assertEqual(self.check().outcome, Outcome.APPROVED)
        rejected = self.check(tests=("other",))
        self.assertEqual(
            (rejected.outcome, self.states(rejected)), (Outcome.REJECTED, {"mirror_tests": "rejected"})
        )
        self.assertEqual(self.check(tests=("other", "shader-contracts")).outcome, Outcome.APPROVED)

    def test_layout_header_change_alone_also_requires_the_test(self) -> None:
        self.write("src/sky_layout.hpp", "struct Sky { float a, b; };\n")
        self.assertEqual(self.check(tests=()).outcome, Outcome.REJECTED)

    def test_unrelated_change_requires_nothing(self) -> None:
        self.write("notes.md", "other\n")
        self.assertEqual(self.check(tests=()).required_tests, ())

    def test_full_run_requires_nothing_because_there_is_no_change_to_mirror(self) -> None:
        self.assertEqual(self.check(tests=(), full=True).required_tests, ())


class UnknownTestRunTest(RepoTestCase):
    def test_requested_test_that_no_source_declares_is_rejected_by_name(self) -> None:
        verdict = self.check(tests=("other", "zzz-reflect"))
        self.assertEqual(self.states(verdict), {"unknown_test": "rejected"})
        self.assertIn("zzz-reflect", verdict.summary)

    def test_name_present_only_as_text_is_a_warning(self) -> None:
        self.write("CMakeLists.txt", CMAKE + "declare_it(generated-one)\n")
        verdict = self.check(tests=("generated-one",))
        self.assertEqual(
            (verdict.outcome, self.states(verdict)), (Outcome.APPROVED, {"undeclared_test": "warning"})
        )

    def test_declared_tests_pass(self) -> None:
        self.assertEqual(self.check(tests=("other", "shader-contracts")).outcome, Outcome.APPROVED)


class LicenseRunTest(RepoTestCase):
    def manifest(self, entry: dict | None) -> None:
        files = {"assets/a.txt": entry} if entry else {}
        self.write("assets.yaml", json.dumps({"allowed_licenses": ["MIT"], "files": files}))
        self.commit("manifest")
        self.git("branch", "-f", "base", "HEAD")
        self.write("assets/a.txt", "a")

    def test_asset_added_without_a_manifest_entry_is_rejected(self) -> None:
        self.manifest(None)
        self.assertEqual(self.states(self.check()), {"license_integrity": "rejected"})

    def test_asset_with_matching_checksum_and_license_is_accepted(self) -> None:
        self.manifest({"sha256": digest(b"a"), "license": "MIT"})
        self.assertEqual(self.states(self.check()), {})

    def test_asset_edited_after_registration_is_rejected(self) -> None:
        self.manifest({"sha256": digest(b"other"), "license": "MIT"})
        self.assertIn("checksum differs", self.check().summary)

    def test_without_a_manifest_assets_are_not_judged(self) -> None:
        self.write("assets/a.txt", "a")
        self.assertEqual(self.states(self.check()), {})

    def test_notice_naming_a_forbidden_license_alone_is_rejected_but_dual_license_is_not(self) -> None:
        self.write("THIRD_PARTY_NOTICES.md", "| lib | MIT |\n| other | GPL-2.0 |\n")
        self.assertIn("THIRD_PARTY_NOTICES.md:2", self.check().summary)
        self.write("THIRD_PARTY_NOTICES.md", "| lib | MIT |\n| other | GPL-2.0 or MIT |\n")
        self.assertEqual(self.states(self.check()), {})

    def test_asset_that_did_not_change_is_not_judged_again(self) -> None:
        self.write("assets/old.txt", "old")
        self.write("assets.yaml", json.dumps({"allowed_licenses": ["MIT"], "files": {}}))
        self.commit("old asset without entry")
        self.git("branch", "-f", "base", "HEAD")
        self.write("notes.md", "other\n")
        self.assertEqual(self.states(self.check()), {})


class ConflictRunTest(RepoTestCase):
    def test_marker_in_added_lines_is_rejected_with_its_line(self) -> None:
        self.write("src/a.cpp", "x\n<<<<<<< ours\ny\n=======\nz\n>>>>>>> theirs\n")
        self.assertIn("conflict_marker: src/a.cpp:2:", self.check().summary)

    def test_underline_under_a_markdown_title_is_not_a_marker(self) -> None:
        self.write("notes.md", "Title\n=======\ntext\n")
        self.assertEqual(self.states(self.check()), {})

    def test_old_marker_blames_nobody_but_a_full_run_finds_it(self) -> None:
        self.write("src/a.cpp", "<<<<<<< ours\n")
        self.commit("debt")
        self.git("branch", "-f", "base", "HEAD")
        self.assertEqual(self.check().outcome, Outcome.APPROVED)
        self.assertEqual(self.check(full=True).outcome, Outcome.REJECTED)

    def test_each_kind_of_marker_is_found_on_its_own(self) -> None:
        for marker in ("<<<<<<< ours", ">>>>>>> theirs", "||||||| base"):
            with self.subTest(marker=marker):
                self.write("src/a.cpp", f"x\n{marker}\n")
                self.assertIn("conflict_marker: src/a.cpp:2:", self.check().summary)

    def test_marker_text_that_does_not_start_the_line_is_ignored(self) -> None:
        self.write("src/a.cpp", '    <<<<<<< not at the start\n"<<<<<<<"\n')
        self.assertEqual(self.states(self.check()), {})

    def test_ignored_folders_are_judged_by_no_rule_in_either_mode(self) -> None:
        self.write("vendor/lib/a.c", "<<<<<<< x\n")
        self.assertEqual(self.states(self.check()), {})
        self.assertEqual(self.states(self.check(full=True)), {})

    def test_binary_file_types_are_not_read(self) -> None:
        self.write("src/logo.png", "<<<<<<< pretend text\n")
        self.assertEqual(self.states(self.check()), {})

    def test_binary_content_with_nul_bytes_is_not_read_regardless_of_suffix(self) -> None:
        target = self.root / "src" / "blob.dat"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"<<<<<<< pretend text\n\x00\n")
        self.assertEqual(self.states(self.check(full=True)), {})


class GuardRunTest(RepoTestCase):
    def test_changing_a_protected_file_is_rejected(self) -> None:
        self.write("AGENTS.md", "changed\n")
        self.assertEqual(self.states(self.check()), {"protected_file": "rejected"})

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows ignores the case of a file")
    def test_a_protected_file_is_known_in_any_case(self) -> None:
        self.write("claude.md", "new\n")
        self.assertEqual(self.states(self.check()), {"protected_file": "rejected"})

    def test_focused_test_in_a_test_file_is_rejected(self) -> None:
        self.write("tests/spec.test.js", "it.only('x', () => {});\n")
        self.assertEqual(self.states(self.check()), {"focused_test": "rejected"})

    def test_a_function_that_merely_ends_in_fit_is_not_a_focused_test(self) -> None:
        self.write("tests/view_test.cpp", "auto v = Viewport::fit(1, 2);\nobj.fit(3);\n")
        self.assertEqual(self.states(self.check()), {})
        self.write("tests/view.spec.js", "fit('only this', () => {});\n")
        self.assertEqual(self.states(self.check()), {"focused_test": "rejected"})

    def test_focus_text_outside_test_files_is_ignored(self) -> None:
        self.write("notes.md", "it.only('x');\n")
        self.assertEqual(self.states(self.check()), {})

    def test_switched_off_test_is_rejected_unless_the_line_gives_a_reason(self) -> None:
        self.write("tests/other_test.cpp", "CHECK(a);\nCHECK(b);\nDISABLED_case\n")
        self.assertEqual(self.states(self.check()), {"disabled_test": "rejected"})
        self.write("tests/other_test.cpp", "CHECK(a);\nCHECK(b);\nDISABLED_case // reason: flaky, issue 4\n")
        self.assertEqual(self.states(self.check()), {})

    def test_fewer_assertions_only_warn(self) -> None:
        self.write("tests/other_test.cpp", "CHECK(a);\n")
        verdict = self.check()
        self.assertEqual(
            (verdict.outcome, self.states(verdict)), (Outcome.APPROVED, {"test_integrity": "warning"})
        )

    def test_protected_files_are_not_judged_in_a_full_run(self) -> None:
        self.assertEqual(self.check(full=True).outcome, Outcome.APPROVED)


class ErrorRunTest(RepoTestCase):
    def test_folder_without_a_repository_is_an_error_not_an_approval(self) -> None:
        verdict = run(Request(str(self.scratch)), self.config, lambda: 0.0)
        self.assertEqual(verdict.outcome, Outcome.ERROR)
        self.assertIn("git", verdict.summary)

    def test_unknown_base_ref_is_an_error_naming_the_ref(self) -> None:
        verdict = run(Request(str(self.root), "no-such-ref"), self.config, lambda: 0.0)
        self.assertEqual(verdict.outcome, Outcome.ERROR)
        self.assertIn("no-such-ref", verdict.summary)
        self.assertIn("pass --base", verdict.summary)

    def test_base_falls_back_to_the_next_existing_candidate(self) -> None:
        verdict = run(Request(str(self.root)), self.config, lambda: 0.0)
        self.assertEqual((verdict.outcome, verdict.base), (Outcome.APPROVED, "main"))


class StampRunTest(RepoTestCase):
    def test_verdict_goes_stale_when_a_file_or_the_commit_changes(self) -> None:
        stored = self.check().to_dict()
        self.assertTrue(is_current(stored, self.root, self.config))
        self.write("notes.md", "edited\n")
        self.assertFalse(is_current(stored, self.root, self.config))
        self.write("notes.md", "plain\n")
        self.assertTrue(is_current(stored, self.root, self.config))
        self.write("notes.md", "committed\n")
        self.commit("next")
        self.assertFalse(is_current(stored, self.root, self.config))

    def test_full_run_verdict_goes_stale_when_a_file_is_edited(self) -> None:
        stored = self.check(full=True).to_dict()
        self.assertTrue(is_current(stored, self.root, self.config))
        self.write("notes.md", "edited\n")
        self.assertFalse(is_current(stored, self.root, self.config))

    def test_error_verdict_is_never_current(self) -> None:
        self.assertFalse(is_current({"verdict": "error", "stamp": ""}, self.root, self.config))


class CommandLineTest(RepoTestCase):
    def run_main(self, *args: str) -> tuple[int, str]:
        config = self.scratch / "precheck.yaml"
        config.write_text(USER_CONFIG)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main([*args, "--config", str(config)], {"ASTRONOUS_HOME": str(self.scratch / "home")})
        return code, out.getvalue()

    def test_exit_code_is_zero_for_approved_and_one_for_rejected(self) -> None:
        self.assertEqual(self.run_main(str(self.root), "--base", "base")[0], 0)
        self.write("src/a.cpp", "<<<<<<< x\n")
        code, printed = self.run_main(str(self.root), "--base", "base", "--format", "lines")
        self.assertEqual(code, 1)
        self.assertIn("conflict_marker: src/a.cpp:1:", printed)

    def test_verdict_is_stored_under_the_data_home_without_leftovers(self) -> None:
        self.run_main(str(self.root), "--base", "base")
        stored = self.scratch / "home" / "precheck"
        self.assertEqual([item.name for item in stored.iterdir()], ["work.json"])
        self.assertEqual(json.loads((stored / "work.json").read_text())["verdict"], "approved")

    def test_exit_code_is_two_when_the_tool_cannot_run(self) -> None:
        self.assertEqual(self.run_main(str(self.scratch), "--base", "base")[0], 2)

    def test_test_selection_can_come_from_a_file(self) -> None:
        listing = self.scratch / "tests.yaml"
        listing.write_text("tests: [zzz]\n")
        code, printed = self.run_main(str(self.root), "--base", "base", "--tests", f"@{listing}")
        self.assertEqual(code, 1)
        self.assertIn("zzz", printed)

    def test_verify_exits_three_for_a_stale_verdict(self) -> None:
        stored = self.scratch / "verdict.json"
        self.assertEqual(self.run_main(str(self.root), "--base", "base", "--output", str(stored))[0], 0)
        self.assertEqual(self.run_main(str(self.root), "--verify", str(stored))[0], 0)
        self.write("notes.md", "edited\n")
        self.assertEqual(self.run_main(str(self.root), "--verify", str(stored))[0], 3)

    def test_verify_exits_two_when_stored_verdict_is_missing_or_malformed(self) -> None:
        self.assertEqual(self.run_main(str(self.root), "--verify", str(self.scratch / "missing.json"))[0], 2)
        bad = self.scratch / "bad.json"
        bad.write_text("[1, 2]\n")
        self.assertEqual(self.run_main(str(self.root), "--verify", str(bad))[0], 2)


if __name__ == "__main__":
    unittest.main()

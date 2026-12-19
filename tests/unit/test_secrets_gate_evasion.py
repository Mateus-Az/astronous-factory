"""Ways a secret could pass the gate unseen, or leave a masked log in part. Each one was possible once."""

import io
import json
import os
import subprocess
import sys
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

import yaml

from astronous.common.errors import AdapterError, ConfigError
from astronous.safety.secrets_gate import (
    add_waiver,
    check_diff,
    check_folder,
    check_history,
    check_log,
    check_repo,
    fingerprint,
    load_settings,
    load_waivers,
)
from astronous.safety.secrets_gate.cli import main
from tests.unit.test_secrets_gate import (
    BEARER_LINE,
    GITHUB_TOKEN,
    PRIVATE_KEY_HEADER,
    TODAY,
    RepositoryTestCase,
    TemporaryDirectoryTestCase,
    added,
    address,
    found,
)

LITERAL = "9fA3kLm2Qw8ZxC1vB5nM7"
KEY_FOOTER = "-----END " + "RSA PRIVATE KEY-----"
KEY_BODY = [
    "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Us8cKj",
    "Zm9vYmFyYmF6cXV4",
    "",
    "Ab12==",
]
PRIVATE_KEY = [PRIVATE_KEY_HEADER, *KEY_BODY, KEY_FOOTER]


class SpellingTest(TemporaryDirectoryTestCase):
    def rules_in(self, line: str) -> list[str]:
        return [item.rule for item in self.gate().check_patch(added("a.txt", line)).findings]

    def test_a_variable_elsewhere_on_the_line_does_not_clear_a_written_value(self) -> None:
        self.assertEqual(["bearer-token"], self.rules_in(f'curl -H "{BEARER_LINE}" $HOST/x'))
        url = "https://admin:" + "Sup3rPass" + "@db.internal/$DATABASE"
        self.assertEqual(["url-credential"], self.rules_in(url))

    def test_a_quoted_value_with_symbols_a_type_or_an_index_is_found(self) -> None:
        symbols = "Tr0ub4dor" + "&3!horse#battery"
        for line in (
            f'password = "{symbols}"',
            f'API_KEY: str = "{LITERAL}"',
            f'const apiKey: string = "{LITERAL}"',
            f'apiKey := "{LITERAL}"',
            f"'token' => '{LITERAL}'",
            f'headers["X-Api-Key"] = "{LITERAL}"',
        ):
            with self.subTest(line=line):
                self.assertEqual(1, len(self.rules_in(line)))

    def test_templates_and_calls_are_not_values(self) -> None:
        for line in (
            'password = "{{vault_password_1234567}}"',
            'url = f"token={token_1}"',
            'password: "${DATABASE_PASSWORD_1}"',
            "token = tokens[index1].something(long_name_2)",
        ):
            with self.subTest(line=line):
                self.assertEqual([], self.rules_in(line))

    def test_keys_inside_escaped_json_are_found(self) -> None:
        for line in (
            json.dumps({"text": f"first\n{GITHUB_TOKEN}"}),
            json.dumps({"text": json.dumps({"token": LITERAL})}),
            json.dumps({"text": json.dumps({"text": json.dumps({"token": LITERAL})})}),
        ):
            with self.subTest(line=line):
                self.assertEqual(1, len(self.rules_in(line)))

    def test_other_credential_forms_are_found(self) -> None:
        for rule, line in (
            ("url-credential", "redis://:" + "Sup3rPass" + "@cache.internal/0"),
            ("bearer-token", BEARER_LINE.lower()),
            ("basic-credential", "Authorization: Basic " + "dXNlcjpwYXNzd29yZA=="),
            ("private-key", "-----BEGIN " + "PGP PRIVATE KEY BLOCK-----"),
        ):
            with self.subTest(rule=rule):
                self.assertEqual([rule], self.rules_in(line))

    def test_subdomain_reserved_for_examples_is_not_a_person(self) -> None:
        self.assertEqual([], self.rules_in("mail " + address("dev", "mail.example.com")))

    def test_a_very_long_line_is_read_in_bounded_time(self) -> None:
        line = "ab" * 150_000
        self.assertEqual([], self.rules_in(f"{line}@"))
        self.assertEqual([], self.rules_in("token" * 60_000))

    def test_credential_files_of_common_tools_and_repeated_backups_are_blocked_by_name(self) -> None:
        for name in (".netrc", ".git-credentials", "store.PFX", "id_ed25519_sk", "auth.json.old.BAK"):
            with self.subTest(name=name):
                self.assertTrue(self.gate().is_sensitive_name(f"x/{name}"))


class PrivateKeyTest(TemporaryDirectoryTestCase):
    def test_the_whole_key_is_masked_not_only_its_header(self) -> None:
        masked = self.gate().mask_text("\n".join(["before", *PRIVATE_KEY, "after"]))
        for line in filter(None, KEY_BODY):
            self.assertNotIn(line, masked.text)
        self.assertTrue(masked.text.startswith("before\n"))
        self.assertTrue(masked.text.endswith("\nafter"))
        self.assertEqual(masked.text, self.gate().mask_text(masked.text).text)

    def test_the_whole_key_is_masked_when_it_is_one_line_of_json(self) -> None:
        masked = self.gate().mask_text(json.dumps({"key": "\n".join(PRIVATE_KEY), "next": "stays"})).text
        self.assertNotIn(KEY_BODY[0], masked)
        self.assertIn('"next": "stays"', masked)

    def test_the_whole_key_is_masked_in_the_copy_of_a_log(self) -> None:
        clean = self.root / "clean.log"
        check_log(self.gate(), io.StringIO("\n".join(PRIVATE_KEY) + "\n"), "a.log", clean)
        self.assertNotIn(KEY_BODY[0], clean.read_text())

    def test_a_waiver_for_one_key_does_not_cover_another(self) -> None:
        first = self.gate().check_patch(added("k.txt", *PRIVATE_KEY)).findings
        other = (
            self.gate()
            .check_patch(added("k.txt", PRIVATE_KEY_HEADER, KEY_BODY[0][::-1], KEY_FOOTER))
            .findings
        )
        self.assertEqual(
            [("private-key", 1), ("private-key", 1)], [(i.rule, i.line) for i in (*first, *other)]
        )
        self.assertNotEqual(first[0].fingerprint, other[0].fingerprint)

    def test_a_header_named_in_code_hides_nothing_after_it(self) -> None:
        lines = [f'if "{PRIVATE_KEY_HEADER}" in text:', f'    key = "{GITHUB_TOKEN}"', "    return"]
        self.assertEqual(
            {("a.py", 1, "private-key"), ("a.py", 2, "github-token")},
            found(self.gate().check_patch(added("a.py", *lines))),
        )
        self.assertIn("\n    return", self.gate().mask_text("\n".join(lines)).text)

    def test_overlapping_matches_are_masked_to_the_end_of_the_last(self) -> None:
        rules = """
rules:
  - {name: first, category: secret, pattern: 'abc-def'}
  - {name: second, category: secret, pattern: 'def-ghi'}
"""
        self.assertEqual(
            "x [redacted:first] y", self.gate(user_settings=rules).mask_text("x abc-def-ghi y").text
        )


class BranchTest(RepositoryTestCase):
    def commit(self, files: dict[str, bytes]) -> Path:
        repo = self.root / "repo"
        if not repo.exists():
            self.make_repo()
            self.git("checkout", "-q", "-B", "feature", "main")
        for name, content in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(content)
        self.git("add", "-f", ".")
        self.git("commit", "-qm", "change")
        return repo

    def assert_found(self, repo: Path, expected: set[tuple[str, int, str]]) -> None:
        self.assertEqual(expected, found(check_diff(self.gate(), repo, "main")))
        self.assertEqual(expected, found(check_history(self.gate(), repo, "main")))

    def test_attributes_of_the_branch_cannot_hide_a_file(self) -> None:
        line = f'key = "{GITHUB_TOKEN}"\n'.encode()
        repo = self.commit({".gitattributes": b"*.py -diff\n*.md binary\n", "a.py": line, "b.md": line})
        self.assert_found(repo, {("a.py", 1, "github-token"), ("b.md", 1, "github-token")})

    def test_a_carriage_return_inside_a_line_hides_nothing(self) -> None:
        repo = self.commit({"a.txt": f"progress 10%\r{GITHUB_TOKEN}\n".encode()})
        self.assert_found(repo, {("a.txt", 1, "github-token")})

    def test_git_settings_of_the_machine_do_not_change_the_result(self) -> None:
        repo = self.commit({"a.py": f'key = "{GITHUB_TOKEN}"\n'.encode(), "x/.env": b"A=1\n"})
        for setting in ("diff.noprefix", "diff.mnemonicPrefix"):
            with self.subTest(setting=setting):
                self.git("config", setting, "true")
                self.assert_found(repo, {("a.py", 1, "github-token"), ("x/.env", 0, "sensitive-file")})
                self.git("config", "--unset", setting)

    def test_a_git_variable_of_the_caller_does_not_answer_for_another_repository(self) -> None:
        repo = self.commit({"a.py": f'key = "{GITHUB_TOKEN}"\n'.encode()})
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", "-b", "main", str(repo), str(other)], check=True)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):
            self.assert_found(repo, {("a.py", 1, "github-token")})

    @unittest.skipIf(sys.platform == "win32", "reason: Windows paths cannot contain quotes or tabs")
    def test_a_path_that_git_quotes_is_read(self) -> None:
        repo = self.commit({'odd "name"\t/.env': b"A=1\n"})
        self.assert_found(repo, {('odd "name"\t/.env', 0, "sensitive-file")})

    def test_a_non_ascii_path_that_git_quotes_is_read(self) -> None:
        repo = self.commit({"café/.env": b"A=1\n"})
        self.assert_found(repo, {("café/.env", 0, "sensitive-file")})

    def test_what_a_merge_commit_adds_by_itself_is_found(self) -> None:
        repo = self.commit({"a.txt": b"one\ntwo\n"})
        self.git("checkout", "-q", "main")
        (repo / "other.txt").write_text("other\n")
        self.git("add", ".")
        self.git("commit", "-qm", "other")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "--no-commit", "main")
        (repo / "a.txt").write_text(f"one\n{GITHUB_TOKEN}\ntwo\n")
        self.git("commit", "-qam", "merge")
        (repo / "a.txt").write_text("one\ntwo\n")
        self.git("commit", "-qam", "clean")
        self.assertEqual({("a.txt", 2, "github-token")}, found(check_history(self.gate(), repo, "main~1")))

    def test_utf16_text_is_read_and_a_real_binary_is_not(self) -> None:
        line = f'key = "{GITHUB_TOKEN}"\n'
        repo = self.commit(
            {"a.txt": f"first\n{line}".encode("utf-16"), "b.bin": b"\x89P\0\n" + line.encode() + b"\0"}
        )
        self.assert_found(repo, {("a.txt", 2, "github-token")})
        self.assertEqual({("a.txt", 2, "github-token")}, found(check_repo(self.gate(), repo)))

    @unittest.skipIf(sys.platform == "win32", "reason: Windows filenames are always Unicode")
    def test_a_tracked_file_whose_name_is_not_utf8_is_scanned(self) -> None:
        repo = self.commit({os.fsdecode(b"caf\xe9.py"): f'key = "{GITHUB_TOKEN}"\n'.encode()})
        self.assertEqual(1, len(check_repo(self.gate(), repo).findings))

    def test_a_failed_git_command_is_an_error_not_a_clean_report(self) -> None:
        with self.assertRaises(AdapterError):
            check_diff(self.gate(), self.commit({"a.txt": b"x\n"}), "no-such-ref")


class FolderTest(TemporaryDirectoryTestCase):
    def test_a_folder_that_does_not_exist_is_an_error_not_a_clean_scan(self) -> None:
        with self.assertRaises(ConfigError):
            check_folder(self.gate(), self.root / "mistyped")

    @unittest.skipIf(  # reason: POSIX chmod semantics only; Windows ACLs are tested below
        sys.platform == "win32" or os.geteuid() == 0,
        "POSIX chmod semantics only; the administrator reads every file",
    )
    def test_what_cannot_be_read_is_an_error_not_a_clean_scan(self) -> None:
        folder = self.root / "state"
        (folder / "closed").mkdir(parents=True)
        (folder / "a.txt").write_text("x\n")
        for path in (folder / "a.txt", folder / "closed"):
            with self.subTest(path=path.name):
                mode = path.stat().st_mode
                path.chmod(0)
                try:
                    with self.assertRaisesRegex(AdapterError, path.name):
                        check_folder(self.gate(), folder)
                finally:
                    path.chmod(mode)

    @unittest.skipUnless(sys.platform == "win32", "reason: Windows ACL permission check")
    def test_unreadable_path_raises_adapter_error_on_windows(self) -> None:
        folder = self.root / "state"
        (folder / "closed").mkdir(parents=True)
        (folder / "a.txt").write_text("x\n", encoding="utf-8")
        for path in (folder / "a.txt", folder / "closed"):
            with self.subTest(path=path.name):
                subprocess.run(
                    ["icacls", str(path), "/deny", "*S-1-1-0:(RD)"],
                    check=True,
                    capture_output=True,
                )
                try:
                    with self.assertRaisesRegex(AdapterError, path.name):
                        check_folder(self.gate(), folder)
                finally:
                    subprocess.run(
                        ["icacls", str(path), "/reset"],
                        check=True,
                        capture_output=True,
                    )

    def test_a_file_over_the_limit_is_named_in_the_report(self) -> None:
        folder = self.root / "state"
        folder.mkdir()
        (folder / "big.txt").write_text(" " * 3_000_000)
        report = check_folder(self.gate(), folder)
        self.assertEqual(("big.txt",), report.files_too_big)
        self.assertEqual(1, report.to_dict()["summary"]["files_too_big"])

    @unittest.skipIf(sys.platform == "win32", "reason: Windows filenames are always Unicode")
    def test_a_file_name_that_is_not_utf8_does_not_break_the_report(self) -> None:
        folder = self.root / "state"
        folder.mkdir()
        (folder / os.fsdecode(b"caf\xe9.py")).write_text(f'key = "{GITHUB_TOKEN}"\n')
        out = io.BytesIO()
        self.assertEqual(1, main(["folder", str(folder)], stdout=out))
        self.assertEqual(1, json.loads(out.getvalue())["summary"]["blocked"])

    def test_the_masked_copy_cannot_replace_the_log(self) -> None:
        log = self.root / "a.log"
        log.write_text(f"{GITHUB_TOKEN}\n")
        self.assertEqual(2, main(["log", str(log), "--clean-output", str(log)], stdout=io.BytesIO()))
        self.assertIn(GITHUB_TOKEN, log.read_text())


class WaiverLimitsTest(TemporaryDirectoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.catalog = self.root / "waivers.yaml"
        self.request = {
            "path": "app/[id]/page.ts",
            "fingerprint": fingerprint(GITHUB_TOKEN),
            "reason": "public test vector",
            "owner": "owner-a",
            "expires": (TODAY + timedelta(days=30)).isoformat(),
        }

    def test_a_path_with_brackets_is_covered_by_its_own_waiver(self) -> None:
        waiver = add_waiver(self.catalog, self.request, TODAY, 90)
        patch = added("app/[id]/page.ts", f'K = "{GITHUB_TOKEN}"')
        self.assertTrue(self.gate((waiver,)).check_patch(patch).passed)

    def test_a_glob_that_covers_everything_is_refused_however_it_is_written(self) -> None:
        for path in ("*", "**", "**/*", "?*", "*.*"):
            with self.subTest(path=path), self.assertRaises(ConfigError):
                add_waiver(self.catalog, {**self.request, "path": path}, TODAY, 90)

    def test_a_waiver_dated_in_the_future_does_not_last_longer_than_allowed(self) -> None:
        start = TODAY + timedelta(days=4000)
        entry = {**self.request, "path": "a.ts", "created": start, "expires": start + timedelta(days=90)}
        self.catalog.write_text(yaml.safe_dump({"waivers": [entry]}))
        gate = self.gate(tuple(load_waivers(self.catalog, TODAY, 90)))
        self.assertFalse(gate.check_patch(added("a.ts", f'K = "{GITHUB_TOKEN}"')).passed)

    def test_a_date_written_with_a_time_is_read_as_its_day(self) -> None:
        self.catalog.write_text(
            yaml.safe_dump({"waivers": [{**self.request, "created": TODAY}]}).replace(
                "'2030-07-01'", "2030-07-01T10:00:00"
            )
        )
        self.assertEqual("2030-07-01", load_waivers(self.catalog, TODAY, 90)[0].to_dict()["expires"])

    def test_a_malformed_list_is_a_clear_error(self) -> None:
        for text in ("waivers: [text]", "waivers: {a: 1}", "waivers: text"):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                self.catalog.write_text(text)
                load_waivers(self.catalog, TODAY, 90)

    def test_waivers_added_at_the_same_time_are_all_kept(self) -> None:
        def add(number: int) -> None:
            add_waiver(self.catalog, {**self.request, "path": f"file-{number}.ts"}, TODAY, 90)

        workers = [threading.Thread(target=add, args=(number,)) for number in range(12)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(12, len(load_waivers(self.catalog, TODAY, 90)))


class SettingsShapeTest(TemporaryDirectoryTestCase):
    def test_a_value_of_the_wrong_shape_is_a_clear_error(self) -> None:
        path = self.root / "settings.yaml"
        for text in (
            "[a, b]",
            "rules: [{pattern: x}]",
            "rules: text",
            "skip_directories: build",
            "actions: text",
            "rules: [{name: a, category: secret, pattern: x, group: first}]",
            "rules: [{name: a, category: secret, pattern: x, needs: token}]",
            "rules: [{name: a, category: secret, pattern: x, continues: '('}]",
        ):
            with self.subTest(text=text), self.assertRaises(ConfigError):
                path.write_text(text)
                load_settings(path)


if __name__ == "__main__":
    unittest.main()

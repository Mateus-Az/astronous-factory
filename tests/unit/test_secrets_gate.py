"""Behavior of the secrets gate: what it blocks, what it leaves alone, and that it never shows a value."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import AdapterError, ConfigError
from astronous.safety.secrets_gate import (
    Gate,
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
from astronous.safety.secrets_gate.detect import Masker
from astronous.safety.secrets_gate.patch import parse_patch
from astronous.safety.secrets_gate.runner import open_log

TODAY = date(2030, 6, 1)
GITHUB_TOKEN = "gh" + "p_" + "a1" * 18
AWS_KEY = "AK" + "IA" + "Z7QX2MNB4TRK9WLP"
GOOGLE_KEY = "AI" + "za" + "Sy" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
GITHUB_FINE_GRAINED_TOKEN = "github" + "_pa" + "t_" + "A1b2C3d4E5f6G7h8I9j0K1l2"
SK_KEY = "sk" + "-" + "proj-" + "Ab12" * 9
SLACK_TOKEN = "xo" + "xb-" + "1234567890-abcdefghij"
HUGGINGFACE_TOKEN = "hf" + "_" + "AbCd1234" * 4
JWT = "ey" + "Jhbc" + "GciOiJIUzI1NiJ9.ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27uhbUJU1p1r"
PRIVATE_KEY_HEADER = "-----BEGIN " + "RSA PRIVATE KEY-----"
URL_WITH_PASSWORD = "postgres://admin:" + "Sup3rPass" + "@db.internal/app"
BEARER_LINE = "Authorization: Bearer " + "abc123def456ghi789jkl"


def address(local: str, domain: str) -> str:
    return f"{local}@{domain}"


EMAIL = address("jane.roe", "mailbox.net")
VALID_TAXPAYER_NUMBER = "529.982" + ".247-25"
TAXPAYER_RULE = """
rules:
  - name: taxpayer-number
    category: personal_data
    pattern: '(?<![\\d.])\\d{3}\\.\\d{3}\\.\\d{3}-\\d{2}(?!\\d)'
    check: cpf_checksum
    needs: ['-']
"""


def added(path: str, *lines: str, start: int = 1) -> str:
    """A unified diff that adds `lines` to a new file."""
    body = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +{start},{len(lines)} @@\n{body}"
    )


def found(report: Any) -> set[tuple[str, int, str]]:
    return {(item.path, item.line, item.rule) for item in report.findings}


class TemporaryDirectoryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def gate(self, waivers: tuple[Any, ...] = (), user_settings: str = "", today: date = TODAY) -> Gate:
        config = self.root / "settings.yaml"
        config.write_text(user_settings)
        return Gate(load_settings(config if user_settings else None), waivers, today)


class DetectionTest(TemporaryDirectoryTestCase):
    def rules_in(self, line: str) -> list[str]:
        return [item.rule for item in self.gate().check_patch(added("a.txt", line)).findings]

    def test_each_service_key_format_is_blocked_under_its_own_rule(self) -> None:
        cases = [
            ("github-token", GITHUB_TOKEN),
            ("github-token", GITHUB_FINE_GRAINED_TOKEN),
            ("aws-access-key", AWS_KEY),
            ("google-api-key", GOOGLE_KEY),
            ("sk-api-key", SK_KEY),
            ("slack-token", SLACK_TOKEN),
            ("huggingface-token", HUGGINGFACE_TOKEN),
            ("jwt", JWT),
        ]
        for rule, value in cases:
            with self.subTest(rule=rule, value=value[:6]):
                self.assertEqual([rule], self.rules_in(f"value {value} here"))

    def test_private_key_header_url_password_and_bearer_token_are_blocked(self) -> None:
        self.assertEqual(["private-key"], self.rules_in(PRIVATE_KEY_HEADER))
        self.assertEqual(["url-credential"], self.rules_in(f"url={URL_WITH_PASSWORD}"))
        self.assertEqual(["bearer-token"], self.rules_in(BEARER_LINE))

    def test_long_literal_assigned_to_a_credential_name_is_blocked_but_a_call_is_not(self) -> None:
        self.assertEqual(["credential-assignment"], self.rules_in('api_key = "9fA3kLm2Qw8ZxC1vB5nM7"'))
        self.assertEqual([], self.rules_in("api_key = load_key_from_vault()"))
        self.assertEqual([], self.rules_in('api_key = "short1"'))
        self.assertEqual([], self.rules_in("token = 1234567890123456"))

    def test_value_read_from_the_environment_is_not_a_secret(self) -> None:
        self.assertEqual([], self.rules_in('token = os.environ["SERVICE_TOKEN_9fA3kLm2Qw8Z"]'))
        self.assertEqual([], self.rules_in("TOKEN=${SERVICE_TOKEN_9fA3kLm2Qw8Z}"))
        self.assertEqual([], self.rules_in('token = fallback_9fA3kLm2Qw8ZxC1 or os.environ["TOKEN"]'))
        self.assertEqual([], self.rules_in("db=postgres://admin:${DB_PASSWORD}@db.internal/app"))

    def test_explicit_placeholders_are_not_secrets(self) -> None:
        self.assertEqual([], self.rules_in("API_KEY=YOUR_KEY_HERE_1234567890"))
        self.assertEqual([], self.rules_in(f"export TOKEN={GITHUB_TOKEN[:4]}EXAMPLE{GITHUB_TOKEN[11:]}"))

    def test_personal_email_is_blocked_and_reserved_robot_and_file_names_are_not(self) -> None:
        self.assertEqual(["email"], self.rules_in(f"contact: {EMAIL}"))
        for harmless in (
            address("dev", "example.com"),
            address("git", "github.com") + ":org/repo.git",
            address("noreply", "mailbox.net"),
            address("icon", "2x.png"),
        ):
            with self.subTest(harmless=harmless):
                self.assertEqual([], self.rules_in(harmless))

    def test_phone_number_counts_only_next_to_a_label(self) -> None:
        self.assertEqual(["phone-number"], self.rules_in("mobile: (11) 98765-4321"))
        self.assertEqual([], self.rules_in("version 11 98765-4321"))
        self.assertEqual(["phone-number"], self.rules_in("phone +" + "49 30 55501-0101"))
        self.assertEqual([], self.rules_in("phone updated 2024-05-06"))
        self.assertEqual([], self.rules_in("call the phone team, build 11 98765-4321"))

    def test_taxpayer_number_rule_from_the_user_checks_the_digits(self) -> None:
        gate = self.gate(user_settings=TAXPAYER_RULE)
        report = gate.check_patch(added("a.txt", VALID_TAXPAYER_NUMBER, "123.456.789-00", "111.111.111-11"))
        self.assertEqual({("a.txt", 1, "taxpayer-number")}, found(report))

    def test_value_is_reported_by_fingerprint_and_never_shown(self) -> None:
        report = self.gate().check_patch(
            added("a.py", f'k = "{GITHUB_TOKEN}"', f"mail {EMAIL}", PRIVATE_KEY_HEADER)
        )
        text = json.dumps(report.to_dict())
        self.assertEqual(fingerprint(GITHUB_TOKEN), report.findings[0].fingerprint)
        self.assertEqual(12, len(report.findings[0].fingerprint))
        for secret in (GITHUB_TOKEN, EMAIL, "PRIVATE KEY"):
            self.assertNotIn(secret, text)

    def test_two_rules_on_the_same_characters_report_once(self) -> None:
        self.assertEqual(["github-token"], self.rules_in(f"api_key={GITHUB_TOKEN}"))

    def test_user_rule_without_needs_still_detects_matches(self) -> None:
        gate = self.gate(
            user_settings="rules:\n  - {name: custom-key, category: secret, pattern: 'CUSTOM_[0-9]{8}'}\n"
        )
        self.assertEqual(
            {("a.txt", 1, "custom-key")}, found(gate.check_patch(added("a.txt", "key = CUSTOM_12345678")))
        )

    def test_literal_at_exact_minimum_length_is_blocked(self) -> None:
        exact_16 = "a1b2c3d4e5f6g7h8"
        self.assertEqual(["credential-assignment"], self.rules_in(f'api_key = "{exact_16}"'))

    def test_adjacent_secrets_without_separator_are_both_found_and_masked(self) -> None:
        adjacent = f"{PRIVATE_KEY_HEADER}{AWS_KEY}"
        self.assertEqual(["private-key", "aws-access-key"], self.rules_in(adjacent))
        self.assertEqual(
            "[redacted:private-key][redacted:aws-access-key]", self.gate().mask_text(adjacent).text
        )


class SensitiveNameTest(TemporaryDirectoryTestCase):
    def test_credential_files_are_blocked_by_name(self) -> None:
        names = [
            ".env",
            ".env.production",
            "tools/auth.json",
            "id_rsa",
            ".aws/credentials",
            "ca.pem",
            "x/server.key",
            "cert.p12",
            ".npmrc",
            "service-account-prod.json",
            "credentials.json",
        ]
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(self.gate().is_sensitive_name(name))

    def test_a_backup_of_a_credential_file_is_as_sensitive_as_the_file(self) -> None:
        self.assertTrue(self.gate().is_sensitive_name("tools/auth.json.bak-3"))

    def test_templates_and_look_alike_names_are_not_blocked(self) -> None:
        for name in (".env.example", ".env.sample", "engine/keyboard.cpp", "dotenv_docs.md", "docs/env.md"):
            with self.subTest(name=name):
                self.assertFalse(self.gate().is_sensitive_name(name))

    def test_sensitive_file_is_reported_without_a_line_number(self) -> None:
        report = self.gate().check_patch(added(".env", "A=1"))
        self.assertEqual({(".env", 0, "sensitive-file")}, found(report))
        self.assertEqual("sensitive_file", report.findings[0].category)


class PatchTest(TemporaryDirectoryTestCase):
    def test_line_numbers_follow_the_hunk_header_and_context_lines(self) -> None:
        text = (
            "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -4,3 +4,4 @@ def f():\n a\n-old\n+new\n b\n"
            f'+k = "{GITHUB_TOKEN}"\n c\n'
        )
        self.assertEqual(
            [("x.py", 7)], [(item.path, item.line) for item in self.gate().check_patch(text).findings]
        )

    def test_header_lines_that_start_with_plus_are_not_content(self) -> None:
        patch = parse_patch(added("a.txt", "one"))
        self.assertEqual(["one"], [line.text for line in patch.added])

    def test_removed_lines_are_not_read(self) -> None:
        text = f'diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -3 +3 @@\n-x = "{GITHUB_TOKEN}"\n+x = 1\n'
        self.assertTrue(self.gate().check_patch(text).passed)

    def test_deleting_a_credential_file_is_fine_in_a_diff_and_a_finding_in_a_history(self) -> None:
        text = "diff --git a/.env b/.env\ndeleted file mode 100644\n--- a/.env\n+++ /dev/null\n@@ -1 +0,0 @@\n-A=1\n"
        self.assertTrue(self.gate().check_patch(text).passed)
        self.assertFalse(self.gate().check_history(text).passed)

    def test_the_report_does_not_depend_on_the_order_of_the_files(self) -> None:
        blocks = [added("a.py", f"k={GITHUB_TOKEN}"), added(".env", "A=1"), added("c.md", f"mail {EMAIL}")]
        expected = found(self.gate().check_patch("".join(blocks)))
        for order in ([2, 0, 1], [1, 2, 0], [2, 1, 0]):
            with self.subTest(order=order):
                self.assertEqual(expected, found(self.gate().check_patch("".join(blocks[i] for i in order))))

    def test_files_checked_counts_each_touched_file_once(self) -> None:
        report = self.gate().check_patch(added("a.py", "x = 1") + added("b.py", "y = 2"))
        self.assertEqual(2, report.files_checked)


class WaiverTest(TemporaryDirectoryTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.catalog = self.root / "waivers.yaml"
        self.patch = added("qa/vector.py", f'K = "{GITHUB_TOKEN}"')
        self.request = {
            "path": "qa/*.py",
            "rule": "github-token",
            "fingerprint": fingerprint(GITHUB_TOKEN),
            "reason": "public test vector",
            "owner": "owner-a",
            "expires": (TODAY + timedelta(days=30)).isoformat(),
        }

    def waived_gate(self, today: date = TODAY) -> Gate:
        add_waiver(self.catalog, self.request, TODAY, 90)
        return self.gate(load_waivers(self.catalog, today, 90), today=today)  # type: ignore[arg-type]

    def test_active_waiver_moves_the_finding_to_waived_and_the_gate_passes(self) -> None:
        report = self.waived_gate().check_patch(self.patch)
        self.assertTrue(report.passed)
        self.assertEqual(1, len(report.waived))
        self.assertTrue(report.waived[0].waiver_id.startswith("waiver-"))

    def test_another_value_in_the_same_file_is_still_blocked(self) -> None:
        other = added("qa/vector.py", f'K = "{GITHUB_TOKEN[:-1]}z"')
        self.assertFalse(self.waived_gate().check_patch(other).passed)

    def test_the_same_value_in_another_path_is_still_blocked(self) -> None:
        self.assertFalse(
            self.waived_gate().check_patch(added("src/vector.py", f'K = "{GITHUB_TOKEN}"')).passed
        )

    def test_the_same_value_under_another_rule_is_still_blocked(self) -> None:
        self.request["rule"] = "jwt"
        self.assertFalse(self.waived_gate().check_patch(self.patch).passed)

    def test_expired_waiver_blocks_again_and_says_so(self) -> None:
        report = self.waived_gate(today=TODAY + timedelta(days=31)).check_patch(self.patch)
        self.assertFalse(report.passed)
        self.assertTrue(report.findings[0].waiver_expired)

    def test_waiver_that_could_cover_everything_or_lasts_too_long_is_refused(self) -> None:
        bad_requests = {
            "any path": {"path": "*"},
            "no fingerprint": {"fingerprint": ""},
            "malformed fingerprint": {"fingerprint": "not-a-hash"},
            "no reason": {"reason": ""},
            "no owner": {"owner": ""},
            "too long": {"expires": (TODAY + timedelta(days=91)).isoformat()},
            "already expired": {"expires": (TODAY - timedelta(days=1)).isoformat()},
            "not a date": {"expires": "someday"},
        }
        for name, change in bad_requests.items():
            with self.subTest(name=name), self.assertRaises(ConfigError):
                add_waiver(self.catalog, {**self.request, **change}, TODAY, 90)
        self.assertFalse(self.catalog.exists())

    def test_one_waiver_covers_a_credential_file_name_wherever_it_sits(self) -> None:
        add_waiver(
            self.catalog,
            {
                **self.request,
                "path": "fixtures/*",
                "rule": "sensitive-file",
                "fingerprint": fingerprint(".env"),
            },
            TODAY,
            90,
        )
        gate = self.gate(load_waivers(self.catalog, TODAY, 90))  # type: ignore[arg-type]
        self.assertTrue(
            gate.check_patch(added("fixtures/a/.env", "A=1") + added("fixtures/b/.env", "A=1")).passed
        )
        self.assertFalse(gate.check_patch(added("src/.env", "A=1")).passed)

    def test_adding_the_same_waiver_again_renews_it_instead_of_duplicating(self) -> None:
        add_waiver(self.catalog, self.request, TODAY, 90)
        add_waiver(
            self.catalog, {**self.request, "expires": (TODAY + timedelta(days=60)).isoformat()}, TODAY, 90
        )
        waivers = load_waivers(self.catalog, TODAY, 90)
        self.assertEqual([TODAY + timedelta(days=60)], [waiver.expires for waiver in waivers])

    def test_a_broken_waiver_file_is_an_error_and_never_an_empty_list(self) -> None:
        for content in ("waivers: [oops", "waivers:\n  - path: a\n", "- just\n- a list\n"):
            self.catalog.write_text(content)
            with self.subTest(content=content), self.assertRaises(ConfigError):
                load_waivers(self.catalog, TODAY, 90)

    def test_no_waiver_file_means_no_waivers(self) -> None:
        self.assertEqual([], load_waivers(self.root / "missing.yaml", TODAY, 90))

    def test_waiver_expiring_today_or_at_exact_max_days_is_valid_and_active(self) -> None:
        for delta in (0, 90):
            with self.subTest(days=delta):
                self.request["expires"] = (TODAY + timedelta(days=delta)).isoformat()
                report = self.waived_gate(today=TODAY).check_patch(self.patch)
                self.assertTrue(report.passed)
                self.assertEqual(1, len(report.waived))

    def test_waiver_max_days_is_measured_from_its_created_date(self) -> None:
        created = (TODAY - timedelta(days=80)).isoformat()
        expires = (TODAY + timedelta(days=15)).isoformat()
        self.catalog.write_text(
            "waivers:\n"
            f"  - path: qa/*.py\n    rule: github-token\n    fingerprint: {fingerprint(GITHUB_TOKEN)}\n"
            f"    reason: r\n    owner: o\n    created: {created}\n    expires: {expires}\n"
        )
        with self.assertRaises(ConfigError):
            load_waivers(self.catalog, TODAY, 90)


class SettingsTest(TemporaryDirectoryTestCase):
    def load(self, text: str) -> Any:
        path = self.root / "settings.yaml"
        path.write_text(text)
        return load_settings(path)

    def test_a_limit_that_is_not_a_number_is_refused_so_that_it_cannot_switch_the_check_off(self) -> None:
        with self.assertRaisesRegex(ConfigError, "max_file_mb"):
            self.load("max_file_mb: .nan\n")

    def test_user_rule_is_added_and_a_rule_with_the_same_name_replaces_the_packaged_one(self) -> None:
        settings = self.load(
            "rules:\n  - {name: email, category: personal_data, pattern: 'zz'}\n"
            "  - {name: extra, category: secret, pattern: 'zzz'}\n"
        )
        names = [rule.name for rule in settings.rules]
        self.assertEqual(1, names.count("email"))
        self.assertIn("extra", names)
        self.assertIn("github-token", names)
        self.assertEqual("zz", next(rule for rule in settings.rules if rule.name == "email").pattern)

    def test_disabled_rule_no_longer_matches(self) -> None:
        gate = self.gate(user_settings="disabled_rules: [email]\n")
        self.assertTrue(gate.check_patch(added("a.md", f"mail {EMAIL}")).passed)

    def test_invalid_settings_are_refused_with_the_name_of_the_problem(self) -> None:
        bad = {
            "unknown key": "colour: red\n",
            "unknown disabled rule": "disabled_rules: [nothing]\n",
            "bad regular expression": "rules:\n  - {name: a, category: secret, pattern: '('}\n",
            "unknown check": "rules:\n  - {name: a, category: secret, pattern: x, check: magic}\n",
            "unknown category": "rules:\n  - {name: a, category: mystery, pattern: x}\n",
            "group out of range": "rules:\n  - {name: a, category: secret, pattern: x, group: 3}\n",
            "negative size": "max_file_mb: -1\n",
            "missing field": "rules:\n  - {name: a}\n",
        }
        for name, text in bad.items():
            with self.subTest(name=name), self.assertRaises(ConfigError):
                self.load(text)

    def test_list_values_replace_the_packaged_list(self) -> None:
        gate = self.gate(user_settings="reserved_email_domains: [mailbox.net]\n")
        self.assertTrue(gate.check_patch(added("a.md", f"mail {EMAIL}")).passed)
        self.assertFalse(gate.check_patch(added("a.md", "mail " + address("a.b", "example.com"))).passed)


class MaskTest(TemporaryDirectoryTestCase):
    def test_each_match_becomes_a_marker_with_the_rule_name(self) -> None:
        result = self.gate().mask_text(f"a {GITHUB_TOKEN} b\n{BEARER_LINE}\nmail {EMAIL}\n")
        self.assertTrue(
            result.text.startswith(
                "a [redacted:github-token] b\nAuthorization: Bearer [redacted:bearer-token]\n"
            )
        )
        self.assertIn("mail [redacted:email]", result.text)
        self.assertEqual(3, result.replacements)
        self.assertEqual(("bearer-token", "email", "github-token"), result.rules)

    def test_text_without_a_match_comes_back_identical(self) -> None:
        text = "nothing\r\n\ttab  \nno final newline"
        self.assertEqual(text, self.gate().mask_text(text).text)

    def test_masking_twice_changes_nothing_more(self) -> None:
        once = self.gate().mask_text(f"k={GITHUB_TOKEN} {EMAIL} data:image/png;base64,{'QUJD' * 100}")
        twice = self.gate().mask_text(once.text)
        self.assertEqual(once.text, twice.text)
        self.assertEqual(0, twice.replacements)

    def test_extra_values_are_replaced_everywhere_and_counted_longest_first(self) -> None:
        result = self.gate().mask_text(
            "inner-secret and inner-secret-long\n", ["inner-secret", "inner-secret-long"]
        )
        self.assertEqual("[redacted] and [redacted]\n", result.text)
        self.assertEqual(2, result.replacements)

    def test_overlapping_extra_values_never_leak_longer_suffix(self) -> None:
        pairs = [(f"tok-{i:02d}", f"tok-{i:02d}-tail") for i in range(16)]
        line = " ".join(longer for _, longer in pairs)
        values = [value for pair in pairs for value in pair]
        masked = self.gate().mask_text(line, values)
        self.assertNotIn("-tail", masked.text)
        self.assertEqual(len(pairs), masked.replacements)

    def test_a_short_token_is_masked_in_a_log_but_not_blocked_in_code(self) -> None:
        gate = self.gate()
        line = "token=" + "tk9" + "Xz81Qa"
        self.assertTrue(gate.check_patch(added("a.py", line)).passed)
        self.assertEqual(
            ["credential-assignment"], [item.rule for item in gate.scan_log_lines("a.log", [line])]
        )
        self.assertEqual("token=[redacted:credential-assignment]", gate.mask_text(line).text)

    def test_base64_attachment_is_masked_but_does_not_block(self) -> None:
        line = "data:image/png;base64," + "QUJD" * 100
        self.assertTrue(self.gate().check_patch(added("a.json", line)).passed)
        self.assertEqual("[redacted:base64-attachment]", self.gate().mask_text(line).text)


class RepositoryTestCase(TemporaryDirectoryTestCase):
    def git(self, *arguments: str) -> str:
        command = [
            "git",
            "-C",
            str(self.root / "repo"),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
        ]
        return subprocess.run([*command, *arguments], check=True, capture_output=True, text=True).stdout

    def make_repo(self, base_branch: str = "main") -> Path:
        """A repository whose feature branch adds a key and removes it again."""
        repo = self.root / "repo"
        repo.mkdir()
        self.git("init", "-q", "-b", base_branch)
        (repo / "a.txt").write_text("one\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "feature")
        (repo / "k.py").write_text(f'x = 1\n\nkey = "{GITHUB_TOKEN}"\n')
        self.git("add", ".")
        self.git("commit", "-qm", "add key")
        (repo / "k.py").write_text("x = 1\n")
        self.git("commit", "-qam", "remove key")
        return repo


class RunnerTest(RepositoryTestCase):
    def test_log_copy_is_masked_atomically_and_the_original_is_untouched(self) -> None:
        log = self.root / "run.ndjson"
        lines = [
            "token=" + "tk9" + "Xz81Qa",
            "https://user:" + "pw9Secret" + "@host/x",
            f"mail {EMAIL}",
            "all normal",
        ]
        log.write_text("\n".join(lines) + "\n")
        original, clean = log.read_bytes(), self.root / "out" / "run.ndjson"
        with open_log(log) as source:
            report = check_log(self.gate(), source, str(log), clean)
        text = clean.read_text()
        self.assertFalse(report.passed)
        self.assertEqual(original, log.read_bytes())
        self.assertEqual(["run.ndjson"], [path.name for path in clean.parent.iterdir()])
        self.assertIn("all normal", text)
        for secret in ("tk9", "pw9Secret", EMAIL):
            self.assertNotIn(secret, text)
        with open_log(clean) as source:
            self.assertTrue(check_log(self.gate(), source, "clean", None).passed)

    def test_log_with_bytes_that_are_not_utf8_survives_the_round_trip(self) -> None:
        log, clean = self.root / "raw.log", self.root / "clean.log"
        log.write_bytes(b"caf\xe9 ok\nfine\n")
        with open_log(log) as source:
            check_log(self.gate(), source, "raw.log", clean)
        self.assertEqual(log.read_bytes(), clean.read_bytes())

    def test_a_failed_masked_copy_leaves_no_partial_file(self) -> None:
        clean = self.root / "clean.log"
        failing = mock.patch.object(Masker, "mask", side_effect=RuntimeError("boom"))
        with self.assertRaises(RuntimeError), failing, open_log(self.root_file("a.log", "x\n")) as source:
            check_log(self.gate(), source, "a.log", clean)
        self.assertEqual([], [path for path in self.root.iterdir() if path.name.startswith(".clean")])
        self.assertFalse(clean.exists())

    def root_file(self, name: str, text: str) -> Path:
        path = self.root / name
        path.write_text(text)
        return path

    def test_folder_scan_finds_backups_and_skips_git_binaries_big_files_and_links(self) -> None:
        folder = self.root / "state"
        (folder / "sub").mkdir(parents=True)
        (folder / ".git").mkdir()
        (folder / ".git" / "config").write_text(GITHUB_TOKEN)
        (folder / "sub" / "forgotten.py").write_text(f'a = 1\nkey = "{GITHUB_TOKEN}"\n')
        (folder / "sub" / "copy.bak-1").write_text("\n\ntoken: " + '"q8Zm4Kp9Lr2Tn6Vw3Xy"\n')
        (folder / "sub" / "data.bin").write_bytes(b"\0" + GITHUB_TOKEN.encode())
        (folder / "big.txt").write_text(GITHUB_TOKEN + " " * 3_000_000)
        outside = self.root_file("outside.txt", GITHUB_TOKEN)
        (folder / "sub" / "link.txt").symlink_to(outside)
        (folder / "link-dir").symlink_to(self.root)
        report = check_folder(self.gate(), folder)
        self.assertEqual(
            {("sub/forgotten.py", 2, "github-token"), ("sub/copy.bak-1", 3, "credential-assignment")},
            found(report),
        )
        self.assertNotIn(GITHUB_TOKEN, json.dumps(report.to_dict()))

    def test_folder_scan_never_reads_the_content_of_a_credential_file(self) -> None:
        folder = self.root / "state"
        folder.mkdir()
        (folder / ".env").write_text(f"K={GITHUB_TOKEN}\n")
        self.assertEqual({(".env", 0, "sensitive-file")}, found(check_folder(self.gate(), folder)))

    def test_repo_scan_covers_only_tracked_files(self) -> None:
        repo = self.make_repo()
        self.git("checkout", "-q", "main")
        (repo / "tracked.py").write_text(f'key = "{GITHUB_TOKEN}"\n')
        (repo / "untracked.py").write_text(f'key = "{GITHUB_TOKEN}"\n')
        self.git("add", "tracked.py")
        self.assertEqual({("tracked.py", 1, "github-token")}, found(check_repo(self.gate(), repo)))

    def test_diff_misses_a_key_added_and_removed_in_the_branch_but_history_finds_its_commit(self) -> None:
        repo = self.make_repo()
        self.assertTrue(check_diff(self.gate(), repo, "main").passed)
        report = check_history(self.gate(), repo, "main")
        added_commit = self.git("rev-parse", "HEAD~1").strip()[:12]
        self.assertEqual([("k.py", 3, added_commit)], [(f.path, f.line, f.commit) for f in report.findings])
        self.assertNotIn(GITHUB_TOKEN, json.dumps(report.to_dict()))

    def test_repo_scan_skips_tracked_files_in_skipped_directories(self) -> None:
        repo = self.make_repo()
        (repo / "node_modules").mkdir()
        (repo / "node_modules" / "lib.js").write_text(f'key = "{GITHUB_TOKEN}"\n')
        self.git("add", "-f", "node_modules/lib.js")
        self.assertTrue(check_repo(self.gate(), repo).passed)

    def test_what_landed_on_the_base_after_the_branch_started_is_not_the_branchs_doing(self) -> None:
        repo = self.make_repo()
        self.git("checkout", "-q", "main")
        (repo / "other.py").write_text(f'key = "{GITHUB_TOKEN}"\n')
        self.git("add", ".")
        self.git("commit", "-qm", "key on main")
        self.git("checkout", "-q", "feature")
        self.assertTrue(check_diff(self.gate(), repo, "main").passed)
        self.assertEqual({"k.py"}, {item.path for item in check_history(self.gate(), repo, "main").findings})

    def test_a_value_the_branch_inherited_and_the_base_later_removed_is_not_the_branchs_doing(self) -> None:
        repo = self.make_repo()
        self.git("checkout", "-q", "main")
        (repo / "old.py").write_text(f'key = "{GITHUB_TOKEN}"\n')
        self.git("add", ".")
        self.git("commit", "-qm", "old key")
        self.git("checkout", "-qb", "second")
        (repo / "b.txt").write_text("two\n")
        self.git("add", ".")
        self.git("commit", "-qm", "unrelated")
        self.git("checkout", "-q", "main")
        self.git("rm", "-q", "old.py")
        self.git("commit", "-qm", "remove old key")
        self.git("checkout", "-q", "second")
        self.assertTrue(check_diff(self.gate(), repo, "main").passed)

    def test_scanning_a_repository_never_runs_its_configured_diff_programs(self) -> None:
        repo = self.make_repo()
        for kind in ("external", "textconv"):
            script = self.root / f"{kind}.sh"
            script.write_text(f"#!/bin/sh\ntouch '{self.root}/{kind}.ran'\ncat \"$2\" 2>/dev/null\n")
            script.chmod(0o755)
        (repo / ".gitattributes").write_text("*.py diff=custom\n")
        self.git("config", "diff.external", str(self.root / "external.sh"))
        self.git("config", "diff.custom.textconv", str(self.root / "textconv.sh"))
        check_diff(self.gate(), repo, "main")
        check_history(self.gate(), repo, "main")
        self.assertEqual([], sorted(path.name for path in self.root.glob("*.ran")))

    def test_diff_of_a_clean_branch_passes_and_counts_the_files(self) -> None:
        repo = self.make_repo()
        self.git("checkout", "-q", "main")
        self.git("checkout", "-qb", "clean")
        (repo / "b.txt").write_text("two\n")
        self.git("add", ".")
        self.git("commit", "-qm", "clean change")
        report = check_diff(self.gate(), repo, "main")
        self.assertTrue(report.passed)
        self.assertEqual(1, report.files_checked)

    def test_a_base_ref_that_looks_like_a_git_option_is_refused(self) -> None:
        repo = self.make_repo()
        with self.assertRaises(ConfigError):
            check_diff(self.gate(), repo, "--output=stolen")
        with self.assertRaises(ConfigError):
            check_history(self.gate(), repo, "--output=stolen")

    def test_file_at_exact_max_file_bytes_is_still_scanned(self) -> None:
        folder = self.root / "exact"
        folder.mkdir()
        gate = self.gate()
        exact = folder / "at_limit.txt"
        payload = GITHUB_TOKEN.encode()
        exact.write_bytes(payload + b" " * (gate.settings.max_file_bytes - len(payload)))
        self.assertEqual({("at_limit.txt", 1, "github-token")}, found(check_folder(gate, folder)))

    def test_not_a_repository_is_an_adapter_error_that_says_what_to_check(self) -> None:
        with self.assertRaises(AdapterError) as context:
            check_diff(self.gate(), self.root, "main")
        self.assertIn("check the path", str(context.exception))


class CommandLineTest(RepositoryTestCase):
    def run_cli(self, *argv: str, stdin: bytes = b"") -> tuple[int, str, str]:
        out, err = io.BytesIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            status = main(list(argv), stdin=io.BytesIO(stdin), stdout=out, clock=lambda: 1_900_000_000.0)
        return status, out.getvalue().decode(), err.getvalue()

    def test_exit_status_is_0_when_clean_1_when_blocked_and_2_on_bad_input(self) -> None:
        patch = self.root / "p.diff"
        patch.write_text(added("a.cpp", f'k = "{GITHUB_TOKEN}"'))
        clean = self.root / "c.diff"
        clean.write_text(added("a.cpp", "int k;"))
        blocked, out, err = self.run_cli("patch", str(patch))
        self.assertEqual(
            (0, 1, 2),
            (self.run_cli("patch", str(clean))[0], blocked, self.run_cli("diff", str(self.root))[0]),
        )
        self.assertEqual(1, json.loads(out)["findings"][0]["line"])
        self.assertNotIn(GITHUB_TOKEN, out + err)

    def test_patch_from_standard_input_and_report_file(self) -> None:
        report_file = self.root / "report.json"
        status, out, _ = self.run_cli(
            "patch", "-", "--output", str(report_file), stdin=added(".env", "A=1").encode()
        )
        self.assertEqual(1, status)
        self.assertEqual(out, report_file.read_text())

    def test_mask_reads_text_and_writes_text(self) -> None:
        values = self.root / "values.txt"
        values.write_text("inner-secret\n")
        status, out, _ = self.run_cli(
            "mask", "--values-file", str(values), stdin=f"x {GITHUB_TOKEN} inner-secret\n".encode()
        )
        self.assertEqual((0, "x [redacted:github-token] [redacted]\n"), (status, out))

    def test_log_from_standard_input_writes_a_clean_copy(self) -> None:
        clean = self.root / "clean.log"
        status, out, _ = self.run_cli(
            "log", "-", "--clean-output", str(clean), stdin=f"k={GITHUB_TOKEN}\n".encode()
        )
        self.assertEqual(1, status)
        self.assertEqual("<stdin>", json.loads(out)["findings"][0]["path"])
        self.assertEqual("k=[redacted:github-token]\n", clean.read_text())

    def test_waiver_added_on_the_command_line_suppresses_the_finding(self) -> None:
        catalog = self.root / "waivers.yaml"
        patch = self.root / "p.diff"
        patch.write_text(added("qa/v.py", f'K = "{GITHUB_TOKEN}"'))
        add = [
            "--waivers",
            str(catalog),
            "waivers",
            "add",
            "--path",
            "qa/*.py",
            "--fingerprint",
            fingerprint(GITHUB_TOKEN),
        ]
        self.assertEqual(
            0, self.run_cli(*add, "--reason", "test vector", "--owner", "a", "--expires", "2030-04-10")[0]
        )
        status, out, _ = self.run_cli("--waivers", str(catalog), "patch", str(patch))
        self.assertEqual((0, 1), (status, json.loads(out)["summary"]["waived"]))
        self.assertEqual(
            "test vector",
            json.loads(self.run_cli("--waivers", str(catalog), "waivers", "list")[1])[0]["reason"],
        )

    def test_waiver_without_a_reason_is_refused_with_status_2(self) -> None:
        status, _, err = self.run_cli(
            "--waivers", str(self.root / "w.yaml"), "waivers", "add", "--path", "a", "--fingerprint", "0" * 12
        )
        self.assertEqual(2, status)
        self.assertIn("reason", err)

    def test_diff_uses_the_base_ref_of_the_settings_unless_one_is_given(self) -> None:
        repo = self.make_repo(base_branch="trunk")
        config = self.root / "settings.yaml"
        config.write_text("base_ref: trunk\n")
        self.assertEqual(0, self.run_cli("--config", str(config), "diff", str(repo))[0])
        self.assertEqual(2, self.run_cli("--config", str(config), "diff", str(repo), "--base", "missing")[0])
        self.assertEqual(1, self.run_cli("--config", str(config), "history", str(repo))[0])

    def test_a_waiver_may_last_at_most_90_days_by_default(self) -> None:
        add = [
            "--waivers",
            str(self.root / "w.yaml"),
            "waivers",
            "add",
            "--path",
            "a",
            "--fingerprint",
            "0" * 12,
        ]
        rest = ["--reason", "r", "--owner", "o"]
        self.assertEqual(2, self.run_cli(*add, *rest, "--expires", "2030-07-01")[0])
        self.assertEqual(0, self.run_cli(*add, *rest, "--expires", "2030-06-01")[0])

    def test_default_files_come_from_the_astronous_home(self) -> None:
        (self.root / "config").mkdir()
        (self.root / "config" / "secrets_gate.yaml").write_text("disabled_rules: [email]\n")
        patch = self.root / "p.diff"
        patch.write_text(added("a.md", f"mail {EMAIL}"))
        with mock.patch.dict(os.environ, {"ASTRONOUS_HOME": str(self.root)}):
            self.assertEqual(0, self.run_cli("patch", str(patch))[0])
        self.assertEqual(1, self.run_cli("--config", str(self.root / "none.yaml"), "patch", str(patch))[0])


class ReviewRegressionTest(TemporaryDirectoryTestCase):
    def test_mask_only_or_later_rule_never_hides_an_earlier_blocking_secret(self) -> None:
        embedded = f"data:text/plain;base64,{'A' * 100}/{AWS_KEY}/{'A' * 100}"
        report = self.gate().check_patch(added("a.txt", embedded))
        self.assertEqual({("a.txt", 1, "aws-access-key")}, found(report))
        email_with_key = f"alice+{AWS_KEY}@mailbox.net"
        report2 = self.gate().check_patch(added("b.txt", email_with_key))
        self.assertEqual(["aws-access-key"], [item.rule for item in report2.findings])

    def test_quoted_and_crlf_diff_headers_still_block_sensitive_files(self) -> None:
        quoted = 'diff --git "a/dir\\t/.env" "b/dir\\t/.env"\n--- "a/dir\\t/.env"\n+++ "b/dir\\t/.env"\n@@ -0,0 +1,1 @@\n+A=1\n'
        self.assertFalse(self.gate().check_patch(quoted).passed)
        crlf = "diff --git a/.env b/.env\r\n--- a/.env\r\n+++ b/.env\r\n@@ -0,0 +1,1 @@\r\n+A=1\r\n"
        self.assertEqual({(".env", 0, "sensitive-file")}, found(self.gate().check_patch(crlf)))

    def test_url_fallback_uppercase_scheme_and_lowercase_bearer_are_blocked(self) -> None:
        gate = self.gate()
        cases = [
            ('URL = os.getenv("DB", "postgres://admin:Sup3rPass@db:5432/app")', "url-credential"),
            ('URL = "POSTGRES://admin:Sup3rPass@db:5432/app"', "url-credential"),
            ("Authorization: bearer abc123def456ghi789jkl", "bearer-token"),
        ]
        for line, rule in cases:
            with self.subTest(line=line):
                self.assertEqual(
                    [rule], [item.rule for item in gate.check_patch(added("a.py", line)).findings]
                )

    def test_regular_file_matching_skip_dir_name_and_double_backup_are_blocked(self) -> None:
        folder = self.root / "project"
        (folder / "scripts").mkdir(parents=True)
        (folder / "scripts" / "build").write_text(f'key = "{AWS_KEY}"\n')
        self.assertEqual({("scripts/build", 1, "aws-access-key")}, found(check_folder(self.gate(), folder)))
        self.assertTrue(self.gate().is_sensitive_name("auth.json.bak~"))
        self.assertTrue(self.gate().is_sensitive_name(".env.old.bak"))

    def test_waiver_rejects_a_path_for_every_file_and_a_start_in_the_future(self) -> None:
        catalog = self.root / "waivers.yaml"
        base = {
            "path": "qa/*.py",
            "rule": "github-token",
            "fingerprint": fingerprint(GITHUB_TOKEN),
            "reason": "test vector",
            "owner": "owner-a",
            "expires": (TODAY + timedelta(days=30)).isoformat(),
        }
        for bad in (
            {"path": "**"},
            {"path": "*/*"},
            {"created": "2099-01-01", "expires": "2099-03-01"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                add_waiver(catalog, {**base, **bad}, TODAY, 90)


if __name__ == "__main__":
    unittest.main()

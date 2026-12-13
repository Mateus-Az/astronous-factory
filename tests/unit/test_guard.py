"""Behavior of the guard: what it denies, what it lets through, and how it fails."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.quality import roles
from astronous.safety.guard import Decision, Event, Guard, InvalidEventError, Scope, build_policy, evaluate
from astronous.safety.guard.audit import audit_log
from astronous.safety.guard.cli import Streams, run
from astronous.safety.guard.policy import Policy
from astronous.safety.guard.shell import UNKNOWN, parse

POLICY = build_policy(
    {
        "protected_worktrees": ["frozen-*"],
        "forbidden_locks": ["/tmp/gpu-*"],
        "blocked_commands": [
            {"command": "cmake", "arguments": ["--build"], "rule": "resource", "reason": "heavy build"},
            {"command": "ninja", "rule": "resource"},
            {"command": "session", "arguments": ["stop", "delete"], "rule": "process"},
        ],
    }
)
SCOPE = Scope(
    worktree="/work/tree", delivery="/work/out", allowed_branch="work/job-1", temporary=("/tmp/job-1",)
)
HOME = "/people/agent"


def identity(path: str) -> str:
    return path


def judge(command: str, policy: Policy = POLICY, **fields: Any) -> Decision:
    fields.setdefault("scope", SCOPE)
    event = Event(
        action="command", command=command, current_dir="/work/tree", environment={"HOME": HOME}, **fields
    )
    return evaluate(event, policy, identity)


def act(action: str, path: str, **fields: Any) -> Decision:
    fields.setdefault("scope", SCOPE)
    event = Event(action=action, path=path, current_dir="/work/tree", environment={"HOME": HOME}, **fields)
    return evaluate(event, POLICY, identity)


class GuardTestCase(unittest.TestCase):
    def assert_denied(self, decision: Decision, rule: str) -> None:
        self.assertFalse(decision.allowed, "expected a denial")
        assert decision.violation is not None
        self.assertEqual(decision.violation.rule, rule)

    def assert_all_denied(self, commands: list[str], rule: str, **fields: Any) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assert_denied(judge(command, **fields), rule)

    def assert_all_allowed(self, commands: list[str], **fields: Any) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(judge(command, **fields).allowed)


class ProcessRuleTest(GuardTestCase):
    def test_process_search_on_whole_command_line_is_denied(self) -> None:
        self.assert_all_denied(
            [
                "pkill -f build",
                "pgrep -af build",
                "pkill -9 -f build",
                "pkill --full build",
                "pkill -fx build",
            ],
            "process",
        )

    def test_process_search_by_name_is_allowed(self) -> None:
        self.assert_all_allowed(["pkill build", "pgrep -x build", "kill 1234", "kill -9 1234"])

    def test_kill_of_many_processes_is_denied(self) -> None:
        self.assert_all_denied(["killall python", "kill -9 -1", "kill -1", "kill 0"], "process")

    def test_blocked_command_with_listed_argument_is_denied(self) -> None:
        self.assert_all_denied(["session stop", "session delete now"], "process")
        self.assert_all_allowed(["session list"])

    def test_wrappers_and_nested_shells_do_not_hide_a_command(self) -> None:
        self.assert_all_denied(
            [
                "sudo -u other env A=1 timeout 5 pkill -f x",
                "FOO=1 nice -n 5 pkill -f x",
                "xargs -n1 pkill -f",
                "bash -c 'pkill -f x'",
                "sh -c \"echo ok && bash -c 'pkill -f x'\"",
                'bash -c "bash -c \'bash -c \\"pkill -f x\\"\'"',
                "echo $(pkill -f x)",
                "echo `pkill -f x`",
                "eval 'pkill -f x'",
            ],
            "process",
        )

    def test_command_lookup_runs_nothing(self) -> None:
        self.assert_all_allowed(["command -v pkill -f"])

    def test_remote_command_is_judged_for_process_rules(self) -> None:
        self.assert_all_denied(["ssh -p 22 host pkill -f x"], "process")


class ResourceRuleTest(GuardTestCase):
    def test_blocked_command_is_denied_with_its_own_reason(self) -> None:
        decision = judge("cmake --build out -j8")
        self.assert_denied(decision, "resource")
        assert decision.violation is not None
        self.assertEqual(decision.violation.reason, "heavy build")
        self.assert_all_denied(["ninja", "ninja -C out"], "resource")

    def test_blocked_command_without_the_listed_argument_is_allowed(self) -> None:
        self.assert_all_allowed(["cmake -S . -B out"])

    def test_shared_lock_cannot_be_taken_or_opened_by_hand(self) -> None:
        self.assert_all_denied(
            ["flock /tmp/gpu-0.lock run", "echo x > /tmp/gpu-0.lock"], "resource", scope=Scope()
        )
        self.assert_all_allowed(["flock /tmp/job-1/own.lock run"])

    def test_resource_rules_do_not_apply_on_a_remote_host(self) -> None:
        self.assert_all_allowed(["ssh host cmake --build out", "ssh host flock /tmp/gpu-0.lock run"])


class GitRuleTest(GuardTestCase):
    def test_push_to_a_protected_branch_is_denied_in_every_form(self) -> None:
        self.assert_all_denied(
            [
                "git push origin HEAD:main",
                "git push origin main",
                "git push origin +main",
                "git push origin work/job-1:master",
                "git push origin refs/heads/main",
                "git -C /elsewhere push origin main",
                "git -c user.name=x push origin main",
                "git push --all origin",
                "git push --mirror origin",
                "git push --delete origin main",
                "git push origin :main",
                "echo ok && bash -c 'git push origin main'",
            ],
            "git",
        )

    def test_push_without_a_destination_goes_to_the_current_branch(self) -> None:
        self.assert_denied(judge("git push", current_branch="main"), "git")
        self.assert_denied(judge("git push origin HEAD", current_branch="main"), "git")
        self.assertTrue(judge("git push", current_branch="work/job-1").allowed)

    def test_ordinary_git_work_is_allowed(self) -> None:
        self.assert_all_allowed(
            [
                "git push origin HEAD:work/job-1",
                "git commit -m done",
                "git log --oneline",
                "git merge origin/main",
                "git stash list",
                "git status && git diff",
            ]
        )

    def test_force_push_is_allowed_only_on_the_tasks_own_branch(self) -> None:
        self.assert_all_denied(
            [
                "git push -f origin work/other",
                "git push --force-with-lease origin work/other",
                "git push origin +work/other",
                "git push --force origin",
            ],
            "git",
        )
        self.assert_all_allowed(["git push -f origin work/job-1", "git push origin +work/job-1"])

    def test_force_push_is_denied_when_no_own_branch_is_declared(self) -> None:
        self.assert_denied(judge("git push -f origin work/job-1", scope=Scope()), "git")

    def test_stash_is_denied_but_listing_it_is_not(self) -> None:
        self.assert_denied(judge("git stash"), "git")
        self.assert_denied(judge("git stash pop"), "git")
        self.assertTrue(judge("git stash list").allowed)

    def test_changes_in_a_protected_worktree_are_denied(self) -> None:
        self.assert_all_denied(
            [
                "cd /srv/frozen-a && git commit -m x",
                "git -C /srv/frozen-a pull",
                "git -C /srv/frozen-a clean -fdx",
            ],
            "git",
        )
        self.assert_all_allowed(["git -C /srv/frozen-a log", "git -C /srv/frozen-a status"])

    def test_git_clean_is_allowed_only_inside_the_scope(self) -> None:
        self.assert_denied(judge("git -C /srv/other clean -fdx"), "removal")
        self.assertTrue(judge("git clean -fdx").allowed)
        self.assertTrue(judge("git -C /srv/other clean -n").allowed)


class RemovalRuleTest(GuardTestCase):
    def test_root_home_and_scope_root_cannot_be_removed(self) -> None:
        self.assert_all_denied(
            ["rm -rf /", "rm -rf /*", "rm -rf ~", "rm -rf $HOME", "rm -rf /work/tree"], "removal"
        )

    def test_the_working_directory_variable_is_known(self) -> None:
        self.assert_all_denied(["rm -rf $PWD", 'rm -rf "$PWD"'], "removal")
        self.assert_all_allowed(["rm -rf $PWD/build"])

    def test_removal_outside_the_scope_is_denied(self) -> None:
        self.assert_all_denied(
            [
                "rm -rf /dev/shm",
                "rm -rf ../other",
                "cd .. && rm -rf tree-two",
                "rmdir /srv/x",
                "unlink /srv/x",
                "find /srv -delete",
                "find /srv/data -name '*.log' -exec rm {} ;",
                "find /srv -type f -delete",
            ],
            "removal",
        )

    def test_removal_inside_the_scope_is_allowed(self) -> None:
        self.assert_all_allowed(
            [
                "rm -rf build-tmp",
                "rm -rf -- -odd-name",
                "rm -rf /work/out/old /tmp/job-1/cache",
                "find . -name '*.o' -delete",
                "find /srv -name '*.o'",
                "cd /tmp/job-1 && rm -rf cache",
            ]
        )

    def test_find_delete_at_the_scope_root_needs_a_test_to_pick_what_goes(self) -> None:
        self.assert_denied(judge("find . -delete"), "removal")
        self.assertTrue(judge("find /work/tree -type f -delete").allowed)

    def test_removal_in_a_protected_worktree_is_denied_even_without_a_scope(self) -> None:
        self.assert_denied(judge("rm -rf /srv/frozen-a/build", scope=Scope()), "removal")

    def test_literal_dollar_in_single_quotes_is_not_the_home_folder(self) -> None:
        self.assert_all_allowed(["rm -rf '$HOME'"])

    def test_text_the_shell_computes_is_never_a_false_alarm(self) -> None:
        self.assert_all_allowed(
            ["rm -rf $(mktemp -d)", "rm -rf $UNSET/x", "cat $(find . -name x)", "X=build; rm -rf $X/out"]
        )

    def test_scope_given_as_a_link_covers_its_real_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            (base / "real").mkdir()
            (base / "link").symlink_to(base / "real")
            event = Event(
                action="command",
                command="rm -rf build",
                current_dir=str(base / "real"),
                scope=Scope(worktree=str(base / "link")),
                environment={"HOME": "/people/agent"},
            )
            self.assertTrue(evaluate(event, POLICY, os.path.realpath).allowed)

    def test_link_that_leaves_the_scope_is_followed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "tree").mkdir()
            (base / "outside").mkdir()
            (base / "tree" / "escape").symlink_to(base / "outside")
            scope = Scope(worktree=str(base / "tree"))
            for command in ("rm -rf escape/data", "rm escape/data"):
                with self.subTest(command=command):
                    event = Event(
                        action="command", command=command, current_dir=str(base / "tree"), scope=scope,
                        environment={"HOME": "/people/agent"},
                    )  # fmt: skip
                    decision = evaluate(event, POLICY, os.path.realpath)
                    self.assert_denied(decision, "removal")


class WriteRuleTest(GuardTestCase):
    def test_protected_files_cannot_be_written_inside_the_scope(self) -> None:
        for path in (
            "AGENTS.md",
            ".github/workflows/ci.yml",
            "state.json",
            "sub/job.json",
            "/work/out/state.json",
        ):
            with self.subTest(path=path):
                self.assert_denied(act("write", path), "write")

    def test_files_inside_the_scope_can_be_written(self) -> None:
        for path in ("src/x.py", "/work/out/REPORT.md", "/tmp/job-1/scratch.txt"):
            with self.subTest(path=path):
                self.assertTrue(act("write", path).allowed)

    def test_writing_outside_the_scope_is_denied(self) -> None:
        for path in ("/etc/hosts", "../elsewhere/x", "/work/tree-two/x"):
            with self.subTest(path=path):
                self.assert_denied(act("write", path), "write")

    def test_redirects_and_copies_are_writes(self) -> None:
        self.assert_all_denied(
            [
                "echo x > /etc/hosts",
                "echo x >> ../x",
                "echo x | tee /etc/hosts",
                "cp a.txt /etc/x",
                "mv a /srv/b",
                "ln -s a /srv/l",
            ],
            "write",
        )
        self.assert_all_allowed(
            ["echo x > /dev/null", "echo x 2>&1", "echo x > notes.txt", "cp a b", "make-note 2> /dev/null"]
        )

    def test_declared_nothing_means_no_scope_limit_but_protected_files_stay_protected(self) -> None:
        self.assertTrue(act("write", "/anywhere/x", scope=Scope()).allowed)
        self.assert_denied(act("write", "/anywhere/AGENTS.md", scope=Scope()), "write")

    def test_link_to_a_protected_file_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "AGENTS.md").write_text("x")
            (base / "plain.txt").symlink_to(base / "AGENTS.md")
            event = Event(action="write", path=str(base / "plain.txt"), scope=Scope(worktree=str(base)))
            self.assert_denied(evaluate(event, POLICY, os.path.realpath), "write")

    def test_remote_writes_are_not_judged_here(self) -> None:
        self.assert_all_allowed(["ssh host 'echo x > /etc/hosts'"])


class CredentialRuleTest(GuardTestCase):
    def test_reading_credential_files_is_denied(self) -> None:
        for path in (
            ".env",
            ".env.production",
            "config/.credentials.json",
            "~/.config/tool/auth.json",
            "credentials-prod.json",
            "keys/server.pem",
            "id_ed25519",
            "~/.aws/credentials",
            "~/.ssh/id_rsa",
            "service-account-ci.json",
            ".npmrc",
        ):
            with self.subTest(path=path):
                self.assert_denied(judge(f"cat {path}"), "credential")

    def test_templates_and_searches_for_the_word_are_allowed(self) -> None:
        self.assert_all_allowed(
            [
                "cat .env.example",
                "cat .env.sample",
                "cat id_rsa.pub",
                "grep -rn credentials src/",
                "grep -rn 'token' .",
            ]
        )

    def test_read_and_search_actions_are_judged_too(self) -> None:
        self.assert_denied(act("read", "/people/agent/.config/tool/auth.json"), "credential")
        self.assert_denied(act("search", "/work/tree/.env"), "credential")
        self.assertTrue(act("read", "/work/tree/src/main.py").allowed)

    def test_redirect_from_a_credential_file_is_denied(self) -> None:
        self.assert_denied(judge("wc -l < .env"), "credential")

    def test_option_with_a_credential_value_is_denied(self) -> None:
        self.assert_denied(judge("tool --config=.env"), "credential")

    def test_a_link_named_innocently_is_followed_on_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / ".env").write_text("SECRET=1")
            (base / "notes").symlink_to(base / ".env")
            event = Event(action="read", path=str(base / "notes"))
            self.assert_denied(evaluate(event, POLICY, os.path.realpath), "credential")

    def test_the_reason_never_echoes_content(self) -> None:
        decision = judge("cat .env --token=abcdef")
        assert decision.violation is not None
        self.assertNotIn("abcdef", decision.violation.reason)


class RoleAndPrecedenceTest(GuardTestCase):
    def test_reviewer_may_read_and_search_only(self) -> None:
        self.assert_denied(judge("ls", role="reviewer"), "role")
        self.assert_denied(act("write", "notes.txt", role="reviewer"), "role")
        self.assertTrue(act("read", "src/x.py", role="reviewer").allowed)
        self.assertTrue(act("search", "src", role="reviewer").allowed)
        self.assert_denied(act("read", ".env", role="reviewer"), "credential")

    def test_every_role_that_only_reads_in_the_roles_module_is_read_only_here(self) -> None:
        shipped = read_yaml(Path(roles.__file__).with_name("roles.yaml"))["roles"]
        readers = {name for name, role in shipped.items() if role["access"] == "read"}
        self.assertLessEqual(readers, build_policy({}).read_only_roles)

    def test_other_roles_are_not_restricted_by_role(self) -> None:
        self.assertTrue(judge("ls", role="coordinator").allowed)

    def test_first_violation_in_rule_order_is_reported(self) -> None:
        self.assert_denied(judge("rm -rf / && cat .env && pkill -f x"), "credential")
        self.assert_denied(judge("rm -rf / && git push origin main && pkill -f x"), "process")
        self.assert_denied(judge("rm -rf / && git push origin main"), "git")
        self.assert_denied(judge("echo x > /etc/hosts; rm -rf /"), "removal")
        self.assert_denied(judge("pkill -f x", role="reviewer"), "role")

    def test_same_event_gives_the_same_verdict(self) -> None:
        command = "rm -rf / && git push origin main && cat .env && pkill -f x"
        verdicts = {judge(command).to_dict()["rule"] for _ in range(5)}
        self.assertEqual(verdicts, {"credential"})

    def test_rule_in_observe_mode_allows_and_reports(self) -> None:
        policy = build_policy({"observe_rules": ["removal"]})
        decision = judge("rm -rf /dev/shm/x", policy=policy)
        self.assertTrue(decision.allowed)
        self.assertEqual([item.rule for item in decision.observed], ["removal"])
        self.assertIn("observe mode: removal", decision.to_dict()["warning"])
        self.assertFalse(judge("rm -rf /dev/shm/x").allowed)

    def test_observe_mode_does_not_hide_a_blocking_rule(self) -> None:
        policy = build_policy({"observe_rules": ["removal"]})
        self.assert_denied(judge("rm -rf /dev/shm/x && cat .env", policy=policy), "credential")


class ShellParsingTest(unittest.TestCase):
    def words(self, text: str, environment: dict[str, str] | None = None) -> list[tuple[str, ...]]:
        return [command.words for command in parse(text, environment or {}).commands]

    def test_separators_split_simple_commands(self) -> None:
        self.assertEqual(
            self.words("a b; c && d || e | f\ng"), [("a", "b"), ("c",), ("d",), ("e",), ("f",), ("g",)]
        )

    def test_quotes_and_escapes_join_words(self) -> None:
        self.assertEqual(self.words("echo 'a b' \"c d\" e\\ f"), [("echo", "a b", "c d", "e f")])

    def test_variables_come_only_from_the_given_environment(self) -> None:
        self.assertEqual(
            self.words("echo $A ${B} ~", {"A": "1", "B": "2", "HOME": "/h"}), [("echo", "1", "2", "/h")]
        )
        self.assertEqual(self.words("echo $A"), [("echo", UNKNOWN)])

    def test_single_quotes_keep_the_dollar_literal(self) -> None:
        self.assertEqual(self.words("echo '$A'", {"A": "1"}), [("echo", "$A")])

    def test_substitutions_are_returned_for_a_second_look(self) -> None:
        parsed = parse("echo $(ls a) `ls b` <(ls c)", {})
        self.assertEqual(parsed.substitutions, ("ls a", "ls b", "ls c"))

    def test_redirect_targets_are_not_words(self) -> None:
        parsed = parse("cmd arg > out.txt 2>&1 < in.txt", {})
        self.assertEqual(parsed.commands[0].words, ("cmd", "arg"))
        self.assertEqual(parsed.commands[0].redirects, ((">", "out.txt"), ("<", "in.txt")))

    def test_here_document_body_is_data_not_commands(self) -> None:
        text = "cat <<EOF\nrm -rf /\nEOF\necho done"
        self.assertEqual(self.words(text), [("cat",), ("echo", "done")])

    def test_comments_are_skipped(self) -> None:
        self.assertEqual(self.words("echo a # rm -rf /\necho b"), [("echo", "a"), ("echo", "b")])


class ConfigurationTest(unittest.TestCase):
    def test_unknown_setting_is_refused_with_its_name(self) -> None:
        with self.assertRaisesRegex(ConfigError, "protected_branchs"):
            build_policy({"protected_branchs": ["main"]})

    def test_unknown_rule_in_observe_list_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "unknown rule"):
            build_policy({"observe_rules": ["nothing"]})

    def test_blocked_command_needs_a_valid_rule(self) -> None:
        with self.assertRaisesRegex(ConfigError, "rule"):
            build_policy({"blocked_commands": [{"command": "x", "rule": "git"}]})

    def test_a_list_you_give_replaces_the_shipped_list(self) -> None:
        policy = build_policy({"protected_branches": ["release"]})
        self.assertEqual(policy.protected_branches, frozenset({"release"}))

    def test_alternatives_merge_per_rule(self) -> None:
        policy = build_policy({"alternatives": {"git": "Ask the coordinator."}})
        self.assertEqual(policy.alternatives["git"], "Ask the coordinator.")
        self.assertIn("credential", policy.alternatives)

    def test_event_must_be_an_object_with_a_known_action(self) -> None:
        with self.assertRaises(InvalidEventError):
            Event.from_mapping(["ls"])
        with self.assertRaises(InvalidEventError):
            Event.from_mapping({"action": "explode"})
        self.assertEqual(Event.from_mapping({"command": "ls"}).action, "command")
        self.assertEqual(Event.from_mapping({"path": "x"}).action, "read")


class RuntimeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.now = 1_000_000.0
        self.environ = {"ASTRONOUS_HOME": str(self.home), "HOME": "/people/agent"}
        self.guard = Guard(self.environ, clock=lambda: self.now, resolve_real=identity)

    def log_lines(self) -> list[dict[str, object]]:
        path = self.home / "guard" / "denials.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def event(self, command: str, **fields: object) -> dict[str, object]:
        return {
            "action": "command",
            "command": command,
            "current_dir": "/work/tree",
            "task": "job-1",
            **fields,
        }


class FailureModeTest(RuntimeTestCase):
    def test_broken_event_is_allowed_with_the_error_reported(self) -> None:
        for raw in (None, ["x"], {"action": "teleport"}, {"command": 5}):
            with self.subTest(raw=raw):
                decision = self.guard.judge(raw)
                self.assertTrue(decision.allowed)
                self.assertIn("InvalidEventError", decision.internal_error or "")

    def test_broken_policy_file_is_allowed_with_the_error_reported(self) -> None:
        (self.home / "config").mkdir()
        (self.home / "config" / "guard.yaml").write_text("protected_branchs: [main]\n")
        decision = Guard(self.environ).judge(self.event("pkill -f x"))
        self.assertTrue(decision.allowed)
        self.assertIn("protected_branchs", decision.internal_error or "")

    def test_switch_off_variable_disables_every_rule(self) -> None:
        guard = Guard({**self.environ, "ASTRONOUS_GUARD": "0"}, resolve_real=identity)
        self.assertTrue(guard.check(self.event("pkill -f x")).allowed)
        self.assertEqual(self.log_lines(), [])

    def test_policy_can_switch_the_guard_off(self) -> None:
        guard = Guard(self.environ, policy=build_policy({"enabled": False}), resolve_real=identity)
        self.assertTrue(guard.check(self.event("pkill -f x")).allowed)

    def test_user_policy_file_is_read_from_the_configuration_folder(self) -> None:
        (self.home / "config").mkdir()
        (self.home / "config" / "guard.yaml").write_text("protected_branches: [release]\n")
        guard = Guard(self.environ, resolve_real=identity)
        self.assertFalse(guard.judge(self.event("git push origin release")).allowed)
        self.assertTrue(guard.judge(self.event("git push origin main")).allowed)

    def test_event_without_environment_uses_the_process_environment(self) -> None:
        self.assertFalse(self.guard.judge(self.event("rm -rf $HOME")).allowed)

    def test_a_failing_log_does_not_turn_a_denial_into_a_permission(self) -> None:
        (self.home / "guard").write_text("a file where the folder should be")
        decision = self.guard.check(self.event("pkill -f x", task=""))
        self.assertFalse(decision.allowed)
        self.assertIsNotNone(decision.internal_error)


class DenialLogTest(RuntimeTestCase):
    def test_denial_is_recorded_without_secrets(self) -> None:
        self.guard.check(self.event("pkill -f x --token abcdef123456"))
        (record,) = self.log_lines()
        self.assertEqual((record["task"], record["rule"], record["simulated"]), ("job-1", "process", False))
        self.assertNotIn("abcdef123456", str(record["command"]))
        self.assertLessEqual(len(str(record["command"])), 80)

    def test_allowed_action_is_not_recorded(self) -> None:
        self.guard.check(self.event("ls"))
        self.assertEqual(self.log_lines(), [])

    def test_observe_mode_records_a_simulated_line_and_allows(self) -> None:
        guard = Guard(
            self.environ, policy=build_policy({"observe_rules": ["process"]}), resolve_real=identity
        )
        decision = guard.check(self.event("pkill -f x"))
        self.assertTrue(decision.allowed)
        self.assertEqual([line["simulated"] for line in self.log_lines()], [True])

    def test_logging_can_be_switched_off(self) -> None:
        guard = Guard(self.environ, policy=build_policy({"log_denials": False}), resolve_real=identity)
        self.assertFalse(guard.check(self.event("pkill -f x")).allowed)
        self.assertEqual(self.log_lines(), [])

    def test_third_denial_of_the_same_rule_for_a_task_is_insistent(self) -> None:
        verdicts = []
        for _ in range(3):
            verdicts.append(self.guard.check(self.event("pkill -f x")).insistent)
            self.now += 60
        self.assertEqual(verdicts, [False, False, True])
        self.assertEqual(self.guard.insistent_tasks(), [{"task": "job-1", "rule": "process", "denials": 3}])

    def test_another_rule_or_another_task_does_not_count(self) -> None:
        self.guard.check(self.event("pkill -f x"))
        self.guard.check(self.event("cat .env"))
        self.guard.check(self.event("pkill -f x", task="job-2"))
        self.assertFalse(self.guard.check(self.event("pkill -f x")).insistent)
        self.assertEqual(self.guard.insistent_tasks(), [])

    def test_old_denials_fall_out_of_the_window(self) -> None:
        self.guard.check(self.event("pkill -f x"))
        self.guard.check(self.event("pkill -f x"))
        self.now += 601
        self.assertFalse(self.guard.check(self.event("pkill -f x")).insistent)

    def test_observed_hits_do_not_count_as_insistence(self) -> None:
        guard = Guard(
            self.environ, policy=build_policy({"observe_rules": ["process"]}), resolve_real=identity
        )
        for _ in range(4):
            guard.check(self.event("pkill -f x"))
        self.assertEqual(guard.insistent_tasks(), [])

    def test_log_lines_that_are_not_records_are_skipped(self) -> None:
        self.guard.check(self.event("pkill -f x"))
        with (self.home / "guard" / "denials.jsonl").open("a") as stream:
            stream.write("5\n[1]\n")
        self.assertFalse(self.guard.check(self.event("pkill -f x")).insistent)
        self.assertEqual(self.guard.insistent_tasks(), [])

    def test_a_log_line_cut_by_a_crash_is_skipped(self) -> None:
        self.guard.check(self.event("pkill -f x"))
        with (self.home / "guard" / "denials.jsonl").open("a") as stream:
            stream.write('{"task": "job-1", "rul')
        self.assertFalse(self.guard.check(self.event("pkill -f x")).insistent)


class FactoryScopeTest(RuntimeTestCase):
    def write_scope(self, task: str, role: str) -> None:
        folder = self.home / "guard" / "scopes"
        folder.mkdir(parents=True)
        (folder / f"{task}.json").write_text(json.dumps({"role": role, "scope": {"worktree": "/work/tree"}}))

    def test_role_written_by_the_factory_beats_the_one_in_the_event(self) -> None:
        event = {"action": "write", "path": "/work/tree/x", "task": "job-1", "role": "coordinator"}
        self.assertTrue(self.guard.judge(event).allowed)
        self.write_scope("job-1", "reviewer")
        self.assertFalse(self.guard.judge(event).allowed)

    def test_scope_written_by_the_factory_beats_the_one_in_the_event(self) -> None:
        self.write_scope("job-1", "builder")
        event = {
            "action": "write",
            "path": "/elsewhere/x",
            "task": "job-1",
            "scope": {"worktree": "/elsewhere"},
        }
        decision = self.guard.judge(event)
        self.assertFalse(decision.allowed)
        assert decision.violation is not None
        self.assertEqual(decision.violation.rule, "write")

    def test_task_name_cannot_point_at_another_file(self) -> None:
        self.write_scope("job-1", "reviewer")
        event = {"action": "write", "path": "/work/tree/x", "task": "../scopes/job-1"}
        self.assertTrue(self.guard.judge(event).allowed)

    def test_unreadable_scope_file_fails_open_and_says_so(self) -> None:
        folder = self.home / "guard" / "scopes"
        folder.mkdir(parents=True)
        (folder / "job-1.json").write_text("{not json")
        decision = self.guard.judge({"action": "write", "path": "/x", "task": "job-1"})
        self.assertTrue(decision.allowed)
        self.assertIn("StateError", decision.internal_error or "")


class AuditTest(RuntimeTestCase):
    def audit(self, lines: list[str], **log_keys: object) -> dict[str, object]:
        return audit_log(lines, self.guard, {"current_dir": "/work/tree"}).to_dict()

    def test_plain_log_reports_each_violation_with_its_line(self) -> None:
        report = self.audit(["pkill -f x", "# note", "ls", "git push origin main"])
        self.assertEqual(report["actions"], 3)
        self.assertEqual(
            report["infractions"],
            [
                {"line": 1, "action": "pkill -f x", "rule": "process"},
                {"line": 4, "action": "git push origin main", "rule": "git"},
            ],
        )

    def test_empty_and_truncated_logs_report_nothing(self) -> None:
        self.assertEqual(self.audit([])["infractions"], [])
        self.assertEqual(self.audit(['{"name": "shell", "input": {"command": "pk'])["infractions"], [])

    def test_tool_calls_are_found_with_the_configured_keys(self) -> None:
        line = json.dumps(
            {
                "message": {
                    "content": [
                        {"name": "shell", "input": {"command": "pkill -f x"}},
                        {"name": "read", "input": {"path": ".env"}},
                    ]
                }
            }
        )
        report = self.audit([line, json.dumps({"name": "other", "input": {"command": "pkill -f x"}})])
        self.assertEqual([item["rule"] for item in report["infractions"]], ["process", "credential"])  # type: ignore[attr-defined]

    def test_command_records_and_repeated_ids_count_once(self) -> None:
        policy = build_policy({"log_command_record_types": ["command_run"]})
        guard = Guard(self.environ, policy=policy, resolve_real=identity)
        record = json.dumps({"item": {"type": "command_run", "id": "a1", "command": "pkill -f x"}})
        report = audit_log([record, record], guard, {}).to_dict()
        self.assertEqual((report["actions"], len(report["infractions"])), (1, 1))  # type: ignore[arg-type]

    def test_audit_never_writes_the_denial_log(self) -> None:
        self.audit(["pkill -f x"])
        self.assertEqual(self.log_lines(), [])


class CommandLineTest(RuntimeTestCase):
    def call(self, argv: list[str], stdin: str = "") -> tuple[int, str, str]:
        streams = Streams(io.StringIO(stdin), io.StringIO(), io.StringIO())
        code = run(argv, self.guard, streams)
        return code, streams.stdout.getvalue(), streams.stderr.getvalue()  # type: ignore[attr-defined]

    def test_evaluate_exit_code_follows_the_decision(self) -> None:
        code, out, _ = self.call(["evaluate", "--command", "pkill -f x", "--dir", "/work/tree"])
        self.assertEqual((code, json.loads(out)["rule"]), (1, "process"))
        code, out, _ = self.call(["evaluate", "--command", "ls"])
        self.assertEqual((code, json.loads(out)["decision"]), (0, "allow"))

    def test_evaluate_reads_json_from_standard_input_and_options_override_it(self) -> None:
        event = json.dumps({"action": "command", "command": "ls", "current_dir": "/work/tree"})
        self.assertEqual(self.call(["evaluate"], event)[0], 0)
        self.assertEqual(self.call(["evaluate", "--command", "pkill -f x"], event)[0], 1)

    def test_evaluate_with_truncated_json_allows_and_reports(self) -> None:
        code, out, _ = self.call(["evaluate"], '{"action": "comm')
        self.assertEqual(code, 0)
        self.assertIn("InvalidEventError", json.loads(out)["internal_error"])

    def test_scope_options_reach_the_rules(self) -> None:
        argv = ["evaluate", "--command", "rm -rf /srv/x", "--worktree", "/work/tree", "--dir", "/work/tree"]
        self.assertEqual(self.call(argv)[0], 1)

    def test_hook_denies_with_exit_two_and_a_message_for_the_agent(self) -> None:
        payload = json.dumps({"tool": "shell", "input": {"command": "pkill -f x"}, "directory": "/work/tree"})
        code, _, err = self.call(["hook", "--task", "job-1"], payload)
        self.assertEqual(code, 2)
        self.assertIn("guard (process)", err)
        self.assertEqual(self.log_lines()[0]["task"], "job-1")

    def test_hook_uses_the_directory_the_agent_works_in(self) -> None:
        payload = {"tool": "shell", "input": {"command": "git commit -m x"}}
        policy = build_policy({"protected_worktrees": ["frozen-*"]})
        guard = Guard(self.environ, policy=policy, resolve_real=identity)
        streams = Streams(
            io.StringIO(json.dumps({**payload, "directory": "/srv/frozen-a"})), io.StringIO(), io.StringIO()
        )
        self.assertEqual(run(["hook"], guard, streams), 2)
        streams = Streams(
            io.StringIO(json.dumps({**payload, "directory": "/srv/mine"})), io.StringIO(), io.StringIO()
        )
        self.assertEqual(run(["hook"], guard, streams), 0)

    def test_hook_allows_what_it_does_not_understand(self) -> None:
        for payload in ("not json", "[1]", json.dumps({"tool": "unmapped", "input": {}}), ""):
            with self.subTest(payload=payload):
                self.assertEqual(self.call(["hook"], payload)[0], 0)

    def test_audit_exit_code_is_one_when_something_would_have_been_denied(self) -> None:
        log = self.home / "agent.log"
        log.write_text("ls\npkill -f x\n")
        code, out, _ = self.call(["audit", str(log), "--dir", "/work/tree"])
        self.assertEqual((code, len(json.loads(out)["infractions"])), (1, 1))
        log.write_text("ls\n")
        self.assertEqual(self.call(["audit", str(log)])[0], 0)

    def test_insistent_lists_tasks(self) -> None:
        for _ in range(3):
            self.guard.check(self.event("pkill -f x"))
        code, out, _ = self.call(["insistent"])
        self.assertEqual((code, json.loads(out)[0]["task"]), (0, "job-1"))

    def test_missing_log_file_is_a_clear_error_not_a_crash(self) -> None:
        code, _, err = self.call(["audit", str(self.home / "none.log")])
        self.assertEqual(code, 2)
        self.assertIn("error", err)


if __name__ == "__main__":
    unittest.main()

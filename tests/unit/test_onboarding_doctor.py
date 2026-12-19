"""Doctor: one fix per problem, no credential read, and the same answer for the same machine."""

import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from astronous.interface.onboarding.doctor import GIB, Check, Here, run_doctor
from astronous.interface.onboarding.host import RealHost
from astronous.interface.onboarding.platform import WINDOWS, which
from tests.unit import onboarding_world as world

KNOWN = ("claude", "codex")
WSL2 = "5.15.153-microsoft-standard-WSL2"
WSL1 = "4.4.0-19041-Microsoft"
LINUX = "6.8.0-45-generic"


class DoctorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name, "home")
        self.home.mkdir()
        self.config = self.home / "astronous.yaml"

    def checks(
        self, host: world.FakeHost, config_text: str | None = None, here: Here | None = None
    ) -> dict[str, Check]:
        if config_text is not None:
            self.config.write_text(config_text)
        return {check.name: check for check in run_doctor(host, self.home, self.config, KNOWN, here)}

    def test_a_healthy_machine_has_no_problem(self) -> None:
        checks = self.checks(world.FakeHost())
        self.assertEqual({c.status for c in checks.values() if c.name not in ("config",)}, {"ok"})

    def test_every_problem_has_exactly_one_fix(self) -> None:
        host = world.FakeHost(
            python=(3, 9, 0), programs={}, free=GIB // 2, skew=60.0, free_ports=False, writable=False
        )
        for check in self.checks(host).values():
            if check.status != "ok":
                self.assertTrue(check.fix, check.name)
                self.assertEqual(check.fix.count("\n"), 0)

    def test_old_python_and_missing_git_fail(self) -> None:
        checks = self.checks(world.FakeHost(python=(3, 10, 4), programs={}))
        self.assertEqual((checks["python"].status, checks["git"].status), ("fail", "fail"))

    def test_old_git_fails_and_a_recent_one_passes(self) -> None:
        self.assertEqual(self.checks(world.FakeHost(git_version="git version 2.20.1"))["git"].status, "fail")
        self.assertEqual(self.checks(world.FakeHost(git_version="git version 2.25.0"))["git"].status, "ok")

    def test_inside_wsl_2_the_doctor_says_so(self) -> None:
        checks = self.checks(world.FakeHost(), here=Here(self.home / "shop", WSL2))
        self.assertEqual(checks["wsl"].status, "ok")
        self.assertIn("WSL 2", checks["wsl"].detail)
        self.assertNotIn("wsl-path", checks)

    def test_wsl_1_warns_because_it_has_no_pidfd_open(self) -> None:
        check = self.checks(world.FakeHost(), here=Here(self.home / "shop", WSL1))["wsl"]
        self.assertEqual(check.status, "warn")
        self.assertIn("pidfd_open", check.detail)
        self.assertIn("wsl --set-version", check.fix)

    def test_a_home_under_mnt_warns_about_the_windows_disk(self) -> None:
        home = Path("/mnt/c/Users/me/.astronous")
        host = world.FakeHost()
        result = run_doctor(host, home, home / "astronous.yaml", KNOWN, Here(home, WSL2))
        checks = {check.name: check for check in result}
        self.assertEqual(checks["wsl-path"].status, "warn")
        self.assertIn(str(home), checks["wsl-path"].detail)

    def test_a_project_folder_under_mnt_warns_about_the_windows_disk(self) -> None:
        folder = Path("/mnt/c/Users/me/shop")
        checks = self.checks(world.FakeHost(), here=Here(folder, WSL2))
        self.assertEqual(checks["wsl-path"].status, "warn")
        self.assertIn(str(folder), checks["wsl-path"].detail)
        self.assertIn("Linux home", checks["wsl-path"].fix)

    def test_a_linux_kernel_gets_no_wsl_check(self) -> None:
        checks = self.checks(world.FakeHost(), here=Here(Path("/mnt/c/Users/me/shop"), LINUX))
        self.assertNotIn("wsl", checks)
        self.assertNotIn("wsl-path", checks)

    def test_agent_programs_named_in_the_adapters_must_exist(self) -> None:
        text = "adapters:\n  a: {start: [claude, run]}\n  b: {start: [vanished, run]}\n"
        checks = self.checks(world.FakeHost(), text)
        self.assertEqual(checks["agent:claude"].status, "ok")
        self.assertEqual(checks["agent:vanished"].status, "fail")

    def test_an_adapter_whose_allow_list_blocks_the_read_commands_is_told_what_to_allow(self) -> None:
        text = "adapters:\n  a: {start: [claude], allowed_commands: [git, cat]}\n  b: {start: [claude]}\n"
        checks = self.checks(world.FakeHost(), text)
        blocked = checks["commands:a"]
        self.assertEqual(blocked.status, "warn")
        self.assertNotIn("commands:b", checks)
        allowed = re.findall("`(.+?)`", blocked.fix)
        self.assertEqual(len(allowed), 2)
        entries = json.dumps(["git", *allowed])
        fixed = self.checks(
            world.FakeHost(), f"adapters:\n  a: {{start: [x], allowed_commands: {entries}}}\n"
        )
        self.assertEqual(fixed["commands:a"].status, "ok")

    def test_without_a_configuration_known_agent_programs_are_looked_for(self) -> None:
        self.assertEqual(self.checks(world.FakeHost())["agent-programs"].status, "ok")
        self.assertEqual(
            self.checks(world.FakeHost(programs={"git": "/usr/bin/git"}))["agent-programs"].status, "warn"
        )

    def test_login_is_only_the_presence_of_the_accounts_folder_never_its_content(self) -> None:
        logged, empty, absent = self.home / "a", self.home / "b", self.home / "c"
        host = world.FakeHost(entries={logged: True, empty: False})
        text = "".join(
            f"  {n}: {{home: {p}, enabled: true}}\n"
            for n, p in (("one", logged), ("two", empty), ("three", absent))
        )
        checks = self.checks(host, "accounts:\n" + text + "  off: {home: /nowhere, enabled: false}\n")
        self.assertEqual(
            [checks[f"login:{n}"].status for n in ("one", "two", "three")], ["ok", "fail", "fail"]
        )
        self.assertNotIn("login:off", checks)
        self.assertEqual(sorted(host.asked), sorted([logged, empty, absent]))

    def test_disk_clock_and_port_thresholds(self) -> None:
        self.assertEqual(self.checks(world.FakeHost(free=5 * GIB))["disk"].status, "warn")
        self.assertEqual(self.checks(world.FakeHost(free=GIB // 2))["disk"].status, "fail")
        self.assertEqual(self.checks(world.FakeHost(free=None))["disk"].status, "warn")
        self.assertEqual(self.checks(world.FakeHost(skew=30.0))["clock"].status, "fail")
        self.assertEqual(self.checks(world.FakeHost(skew=None))["clock"].status, "warn")
        self.assertEqual(self.checks(world.FakeHost(free_ports=False))["port"].status, "warn")

    def test_the_port_comes_from_the_configuration(self) -> None:
        self.assertIn(
            "9001", self.checks(world.FakeHost(), "factory: {listen: '127.0.0.1:9001'}\n")["port"].detail
        )

    def test_a_missing_home_says_to_run_init(self) -> None:
        missing = self.home / "nothing"
        result = run_doctor(world.FakeHost(), missing, missing / "astronous.yaml", KNOWN)
        home = next(c for c in result if c.name == "home")
        self.assertEqual((home.status, home.fix), ("fail", "run: astronous init"))

    def test_secret_files_readable_by_others_fail_with_the_chmod(self) -> None:
        secrets = self.home / "secrets"
        host = world.FakeHost(modes={secrets / "worker": 0o644, secrets / "operator": 0o600})
        checks = self.checks(host)
        self.assertEqual(checks["secret:worker"].status, "fail")
        self.assertIn("chmod 600", checks["secret:worker"].fix)
        self.assertEqual(checks["secret:operator"].status, "ok")

    def test_a_broken_configuration_does_not_stop_the_doctor(self) -> None:
        for text in ("{{{ not yaml", "- a list\n", "adapters: 3\naccounts: [1]\nfactory: x\n"):
            checks = self.checks(world.FakeHost(), text)
            self.assertIn("python", checks)

    def test_the_same_machine_gives_the_same_list(self) -> None:
        host = world.FakeHost(free_ports=False)
        self.assertEqual(
            run_doctor(host, self.home, self.config, KNOWN), run_doctor(host, self.home, self.config, KNOWN)
        )

    def test_the_real_host_answers_every_question_without_failing(self) -> None:
        checks = {c.name: c for c in run_doctor(RealHost(), self.home, self.config, KNOWN)}
        self.assertEqual(checks["python"].status, "ok")
        self.assertIn(checks["clock"].status, ("ok", "fail"))
        self.assertIn(checks["port"].status, ("ok", "warn"))
        memory = RealHost().memory_bytes()
        self.assertIsNotNone(memory)
        assert memory is not None
        self.assertGreater(memory, 0)

    def test_windows_doctor_gives_windows_fixes_and_accepts_windows_secrets(self) -> None:
        secrets = self.home / "secrets"
        host = world.FakeHost(
            programs={},
            free=None,
            skew=30.0,
            free_ports=False,
            writable=False,
            modes={secrets / "worker": 0o666},
            os_platform=WINDOWS,
        )
        checks = self.checks(host)
        self.assertIn("winget install Git.Git", checks["git"].fix)
        self.assertIn("Get-PSDrive", checks["disk"].fix)
        self.assertIn("w32tm /resync", checks["clock"].fix)
        self.assertIn("netstat -ano", checks["port"].fix)
        self.assertIn("icacls", checks["home"].fix)
        self.assertEqual(checks["secret:worker"].status, "ok")

    def test_windows_doctor_fails_for_a_secret_others_can_read(self) -> None:
        secret = self.home / "secrets" / "worker"
        host = world.FakeHost(modes={secret: 0o666}, exposed=(secret,), os_platform=WINDOWS)
        check = self.checks(host)["secret:worker"]
        self.assertEqual(check.status, "fail")
        self.assertIn("icacls", check.fix)

    def test_windows_which_detects_npm_cmd_shims(self) -> None:
        npm_bin = Path(self.temporary.name, "npm-bin")
        npm_bin.mkdir()
        shim = npm_bin / "claude.cmd"
        shim.write_text("@echo off\r\n", encoding="utf-8")
        found = which("claude", path=str(npm_bin), on_windows=True)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(os.path.normcase(found), os.path.normcase(str(shim)))

    def test_windows_backslash_path_in_adapter_start_is_recognised(self) -> None:
        agent_path = r"C:\tools\agent.cmd"
        host = world.FakeHost(
            programs={"git": r"C:\Program Files\Git\cmd\git.exe"},
            modes={Path(agent_path): 0o666},
            os_platform=WINDOWS,
        )
        checks = self.checks(host, f"adapters:\n  a: {{start: ['{agent_path}', run]}}\n")
        self.assertEqual(checks[f"agent:{agent_path}"].status, "ok")

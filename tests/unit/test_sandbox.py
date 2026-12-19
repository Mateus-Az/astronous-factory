"""Decisions of the sandbox: settings, grants, variables, choice of backend and evidence. Nothing here needs a backend."""

import dataclasses
import io
import itertools
import os
import random
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from astronous.common.errors import AstronousError, ConfigError
from astronous.safety.sandbox import (
    Level,
    Sandbox,
    SandboxError,
    Streams,
    Task,
    UnavailableError,
    load_config,
)
from astronous.safety.sandbox.bubblewrap import Bubblewrap
from astronous.safety.sandbox.container import Container
from astronous.safety.sandbox.disk import DiskWatch
from astronous.safety.sandbox.environment import allowed_environment
from astronous.safety.sandbox.grants import Grants, Refusals, resolve_grants
from astronous.safety.sandbox.machine import Finding, inspect
from astronous.safety.sandbox.model import CONTROL, ISOLATION, Mount, Plan, Protection, Role, level_of
from astronous.safety.sandbox.plain import Plain
from astronous.safety.sandbox.scope import Scoped
from astronous.safety.sandbox.system import IS_WINDOWS, windows_backend_problem
from tests.unit.sandbox_world import MEGABYTE, SMALL, SandboxTestCase, small_config

PLAIN = Finding("plain", Plain())


class SettingsTest(SandboxTestCase):
    def load(self, text: str) -> object:
        path = self.root / "sandbox.yaml"
        path.write_text(text, encoding="utf-8")
        return load_config(path)

    def test_the_bundled_settings_refuse_to_run_without_isolation(self) -> None:
        config = load_config(self.root / "missing.yaml")
        self.assertEqual(config.minimum, Level.ISOLATED)
        self.assertFalse(config.roles["reviewer"].writes_workspace)
        self.assertEqual(config.roles["builder"].hosts, ())

    def test_a_role_changes_only_what_it_names(self) -> None:
        self.load("limits: {memory: 1GB}\nroles: {builder: {hosts: [api.example.com], limits: {time: 5m}}}")
        builder = load_config(self.root / "sandbox.yaml").roles["builder"]
        self.assertEqual((builder.limits.memory, builder.limits.time, builder.limits.cpu), (1 << 30, 300, 4))
        self.assertTrue(builder.writes_workspace)
        self.assertIn(".git/hooks", builder.protected)

    def test_broken_settings_are_refused(self) -> None:
        for text in (
            "minimun: strict",
            "minimum: high",
            "minimum: 2",
            "[]x: [",
            "- a",
            "backends: [chroot]",
            "backends: []",
            "limits: {memory: lots}",
            "limits: {memory: -1GB}",
            "limits: {memory: 0}",
            "limits: {time: 5 days}",
            "limits: {cpu: true}",
            "limits: {memroy: 1GB}",
            "limits: 4",
            "toolchain: [relative/path]",
            "toolchain: /usr",
            "container: {image: --privileged}",
            "roles: {builder: {workspace: all}}",
            "roles: {builder: {protected: [../x]}}",
            "roles: {builder: {hosts: ['*']}}",
            "roles: {builder: {hosts: ['https://example.com']}}",
            "roles: {extra: {}}",
            "roles: [builder]",
        ):
            with self.subTest(text), self.assertRaises(ConfigError):
                self.load(text)

    def test_linux_only_backends_are_refused_on_windows(self) -> None:
        for name in ("bubblewrap", "plain+scope", "bubblewrap+scope", "scope", "systemd"):
            problem = windows_backend_problem(name)
            self.assertIsNotNone(problem, name)
            assert problem is not None
            self.assertIn("container", problem)
            self.assertIn("plain", problem)
        for name in ("plain", "container"):
            self.assertIsNone(windows_backend_problem(name), name)
        if IS_WINDOWS:
            for text in ("backends: [bubblewrap]", "backends: [plain+scope]", "backends: [systemd]"):
                with self.subTest(text), self.assertRaisesRegex(ConfigError, "container.*plain"):
                    self.load(text)


class GrantsTest(SandboxTestCase):
    builder = Role(True, (".git/config", ".git/hooks"), (), SMALL)
    reviewer = Role(False, (".git/config",), (), SMALL)

    def grants(self, role: Role | None = None, **task: object) -> Grants:
        fields = {"workspace": self.workspace, **task}
        home = self.root / "home"
        (home / ".ssh").mkdir(parents=True, exist_ok=True)
        refusals = Refusals((home / ".ssh",), (Path("/"), home))
        return resolve_grants(Task("builder", command=("true",), **fields), role or self.builder, refusals)  # type: ignore[arg-type]

    def test_the_home_directory_a_hidden_path_and_the_root_are_never_granted(self) -> None:
        home = self.root / "home"
        (home / ".ssh").mkdir(parents=True)
        (home / "key").symlink_to(home / ".ssh")
        for path in (home, home / ".ssh", home / "key", self.root, Path("/")):
            for field in ("readable", "writable"):
                with self.subTest(path=path, field=field), self.assertRaises(SandboxError):
                    self.grants(**{field: (path,)})
            with self.subTest(workspace=path), self.assertRaises(SandboxError):
                self.grants(workspace=path)

    def test_a_folder_inside_home_can_be_granted(self) -> None:
        tool = self.root / "home" / "tool"
        tool.mkdir(parents=True)
        self.assertIn(Mount(tool, tool, False), self.grants(readable=(tool,)).mounts)

    def test_a_missing_path_is_an_error_and_not_a_silent_gap(self) -> None:
        with self.assertRaisesRegex(SandboxError, "cannot grant"):
            self.grants(readable=(self.root / "nothing",))
        with self.assertRaisesRegex(SandboxError, "not a folder"):
            self.grants(workspace=self.secret)

    def test_a_link_that_points_to_itself_is_an_error(self) -> None:
        loop = self.root / "loop"
        loop.symlink_to(loop)
        with self.assertRaises(SandboxError):
            self.grants(writable=(loop,))

    def test_the_folder_above_a_protected_path_is_mounted_too(self) -> None:
        (self.workspace / ".git" / "hooks").mkdir(parents=True)
        found = {mount.target.relative_to(self.workspace): mount.writable for mount in self.grants().mounts}
        self.assertEqual(found, {Path(): True, Path(".git"): True, Path(".git/hooks"): False})
        self.assertEqual(self.grants().watched, (self.workspace / ".git" / "config",))

    def test_the_file_that_links_a_worktree_is_protected_itself(self) -> None:
        link = self.workspace / ".git"
        link.write_text("gitdir: /elsewhere", encoding="utf-8")
        grants = self.grants()
        self.assertIn(Mount(link, link, False), grants.mounts)
        self.assertEqual(grants.watched, ())

    def test_a_protected_path_that_is_a_link_is_refused(self) -> None:
        (self.workspace / ".git").symlink_to(self.root)
        with self.assertRaisesRegex(SandboxError, "symbolic link"):
            self.grants()

    def test_a_reviewer_gets_a_read_only_workspace_and_its_own_output_folder(self) -> None:
        output = self.workspace / "output"
        output.mkdir()
        grants = self.grants(self.reviewer, writable=(output,))
        self.assertEqual([mount.writable for mount in grants.mounts], [False, True])

    def test_the_order_of_the_grants_changes_nothing(self) -> None:
        folders = []
        for name in ("a", "a/b", "a/b/c", "d"):
            (self.root / name).mkdir()
            folders.append(self.root / name)
        expected = self.grants(readable=tuple(folders)).mounts
        for order in itertools.permutations(folders):
            self.assertEqual(self.grants(readable=order).mounts, expected)


class EnvironmentTest(unittest.TestCase):
    def test_only_listed_names_pass_and_a_pattern_never_takes_a_secret(self) -> None:
        caller = {"PATH": "/bin", "LC_ALL": "C", "LC_API_KEY": "x", "AWS_PROFILE": "x", "LD_PRELOAD": "x"}
        self.assertEqual(allowed_environment(caller, ["PATH", "LC_*"], {}), {"LC_ALL": "C", "PATH": "/bin"})

    def test_an_exact_name_and_a_granted_variable_pass(self) -> None:
        found = allowed_environment({"API_TOKEN": "a", "PATH": "/bin"}, ["API_TOKEN", "PATH"], {"PATH": "/x"})
        self.assertEqual(found, {"API_TOKEN": "a", "PATH": "/x"})

    def test_the_order_of_the_caller_changes_nothing(self) -> None:
        items = [(f"LC_{number}", "x") for number in range(50)]
        expected = list(allowed_environment(dict(items), ["LC_*"], {}))
        random.Random(7).shuffle(items)
        self.assertEqual(list(allowed_environment(dict(items), ["LC_*"], {})), expected)


class ChoiceTest(SandboxTestCase):
    def test_nothing_runs_below_the_required_level(self) -> None:
        marker = self.workspace / "ran"
        config = dataclasses.replace(small_config(), minimum=Level.ISOLATED)
        sandbox = Sandbox(config, os.environ, [Finding("bubblewrap", None, "bwrap is not installed"), PLAIN])
        task = Task("builder", self.workspace, ("touch", str(marker)))
        with self.assertRaisesRegex(
            UnavailableError, "isolated is required.*offers plain.*bwrap is not installed"
        ):
            sandbox.run(task, Streams(io.BytesIO(), io.BytesIO()))
        self.assertFalse(marker.exists())

    def test_a_mistake_in_the_request_is_told_before_a_missing_backend(self) -> None:
        config = dataclasses.replace(small_config(), minimum=Level.ISOLATED)
        sandbox = Sandbox(config, os.environ, [PLAIN])
        for task, message in (
            (Task("builder", Path("/"), ("true",)), "grant"),
            (Task("builder", self.workspace, ("true",), hosts=("*",)), "is not a host"),
        ):
            with self.subTest(message), self.assertRaisesRegex(AstronousError, message):
                sandbox.run(task, Streams(io.BytesIO(), io.BytesIO()))

    def test_a_task_raises_the_required_level_and_never_lowers_it(self) -> None:
        config = dataclasses.replace(small_config(), minimum=Level.PLAIN)
        with self.assertRaises(UnavailableError):
            Sandbox(config, os.environ, [PLAIN]).backend(Level.STRICT)
        strict = dataclasses.replace(config, minimum=Level.STRICT)
        with self.assertRaises(UnavailableError):
            Sandbox(strict, os.environ, [PLAIN]).backend(Level.PLAIN)

    def test_a_level_needs_every_one_of_its_promises(self) -> None:
        self.assertEqual(level_of(ISOLATION | CONTROL), Level.STRICT)
        self.assertEqual(level_of(ISOLATION), Level.ISOLATED)
        for missing in ISOLATION:
            self.assertEqual(level_of((ISOLATION | CONTROL) - {missing}), Level.PLAIN)
        for missing in CONTROL:
            self.assertEqual(level_of((ISOLATION | CONTROL) - {missing}), Level.ISOLATED)

    @unittest.skipIf(IS_WINDOWS, "reason: bubblewrap and systemd are Linux-only")
    def test_a_tool_that_is_installed_and_broken_is_reported_and_not_used(self) -> None:
        tools = self.root / "tools"
        tools.mkdir()
        broken = tools / "bwrap"
        broken.write_text(
            "#!/bin/sh\necho 'no permission to make a namespace' >&2\nexit 1\n", encoding="utf-8"
        )
        broken.chmod(0o755)
        (tools / "systemd-run").symlink_to(broken)
        caller = {"PATH": f"{tools}:{os.environ['PATH']}"}
        findings = {finding.name: finding for finding in inspect(load_config(), caller)}
        self.assertIsNone(findings["bubblewrap"].backend)
        self.assertIn("no permission", findings["bubblewrap"].problem)
        self.assertIsNone(findings["plain+scope"].backend)
        self.assertIsNotNone(findings["plain"].backend)

    @unittest.skipIf(IS_WINDOWS, "reason: systemd scopes are Linux-only")
    def test_a_scope_without_control_of_the_processor_is_not_trusted(self) -> None:
        with mock.patch("astronous.safety.sandbox.machine._probe", return_value="1\n2\nmax 100000"):
            findings = {finding.name: finding for finding in inspect(load_config(), os.environ)}
        for name, finding in findings.items():
            if name.endswith("+scope"):
                self.assertIn("does not control", finding.problem)

    @unittest.skipUnless(IS_WINDOWS, "reason: Windows backend inspection")
    def test_windows_reports_bubblewrap_unavailable_with_alternatives(self) -> None:
        findings = {finding.name: finding for finding in inspect(load_config(), os.environ)}
        self.assertIsNone(findings["bubblewrap"].backend)
        self.assertIn("container", findings["bubblewrap"].problem)
        self.assertIn("plain", findings["bubblewrap"].problem)
        self.assertIsNotNone(findings["plain"].backend)
        assert findings["plain"].backend is not None
        self.assertEqual(level_of(findings["plain"].backend.protections), Level.PLAIN)

    def test_an_unknown_role_and_an_empty_command_are_refused(self) -> None:
        sandbox = Sandbox(small_config(), os.environ, [PLAIN])
        for task in (Task("pilot", self.workspace, ("true",)), Task("builder", self.workspace, ())):
            with self.assertRaises(SandboxError):
                sandbox.run(task, Streams(io.BytesIO(), io.BytesIO()))


class PlainTest(SandboxTestCase):
    def test_the_evidence_says_what_the_plain_backend_does_not_protect(self) -> None:
        evidence = self.run_in(PLAIN, sys.executable, "-c", "").evidence
        self.assertEqual((evidence.backend, evidence.level), ("plain", "plain"))
        self.assertEqual(set(evidence.not_protected), set(Protection) - Plain().protections)
        self.assertIn(Protection.FILES, evidence.not_protected)
        self.assertIn(Protection.NETWORK, evidence.not_protected)

    def test_the_evidence_names_variables_and_never_their_values(self) -> None:
        evidence = self.run_in(
            PLAIN, sys.executable, "-c", "", environment={"API_TOKEN": "the-secret-value"}
        ).evidence
        self.assertIn("API_TOKEN", evidence.environment)
        self.assertNotIn("the-secret-value", str(evidence.as_dict()))

    def test_the_exit_code_and_both_streams_come_back(self) -> None:
        code = "import sys; sys.stdout.buffer.write(b'out\\n'); sys.stderr.buffer.write(b'err\\n'); raise SystemExit(7)"
        result = self.run_in(PLAIN, sys.executable, "-c", code)
        self.assertEqual((result.output, result.errors, result.evidence.exit_code), ("out\n", "err\n", 7))

    @unittest.skipIf(IS_WINDOWS, "reason: POSIX signals are Linux-only")
    def test_a_command_ended_by_a_signal_reports_it_as_a_shell_does(self) -> None:
        self.assertEqual(self.run_in(PLAIN, "sh", "-c", "kill -9 $$").evidence.exit_code, 137)

    def test_a_command_that_does_not_exist_fails_with_its_name(self) -> None:
        result = self.run_in(PLAIN, "no-such-command")
        self.assertNotEqual(result.evidence.exit_code, 0)
        self.assertIn("cannot start no-such-command", result.errors)

    def test_a_protected_path_that_appears_is_reported(self) -> None:
        evidence = self.run_in(
            PLAIN, sys.executable, "-c", "from pathlib import Path; Path('.git/hooks').mkdir(parents=True)"
        ).evidence
        self.assertEqual(evidence.protected_created, (str(self.workspace / ".git" / "hooks"),))


class ArgumentsTest(SandboxTestCase):
    def plan(self, **changes: object) -> Plan:
        mounts = (Mount(self.workspace, self.workspace, True),)
        values = {"environment": {"API_TOKEN": "the-secret-value"}, "mounts": mounts, "gate": None, **changes}
        return Plan("run-1", self.root, ("true",), self.workspace, limits=SMALL, **values)  # type: ignore[arg-type]

    def test_no_backend_puts_a_value_of_a_variable_in_its_arguments(self) -> None:
        backends: list[Plain | Bubblewrap | Scoped | Container] = [Plain(), Container("podman", "image", {})]
        if not IS_WINDOWS:
            bubblewrap = Bubblewrap("/usr/bin/bwrap", ())
            backends += [bubblewrap, Scoped(bubblewrap, {})]
        for backend in backends:
            with self.subTest(backend.name):
                self.assertNotIn("the-secret-value", " ".join(backend.launch(self.plan()).argv))

    def test_a_scope_sets_every_limit_it_promises(self) -> None:
        argv = Scoped(Plain(), {}).launch(self.plan()).argv
        for expected in (
            "MemoryMax=100663296",
            "MemorySwapMax=0",
            "TasksMax=40",
            "CPUQuota=100%",
            "RuntimeMaxSec=75",
        ):
            self.assertIn(f"--property={expected}", argv)

    def test_a_container_never_downloads_and_is_closed(self) -> None:
        for program in ("podman", "docker"):
            argv = Container(program, "image", {}).launch(self.plan()).argv
            for expected in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--rm"):
                self.assertIn(expected, argv)

    def test_an_end_that_cannot_be_confirmed_is_an_error(self) -> None:
        late = subprocess.TimeoutExpired("program", 1)
        for backend in (Scoped(Plain(), {}), Container("podman", "image", {})):
            with (
                self.subTest(backend.name),
                mock.patch("subprocess.run", side_effect=late),
                self.assertRaisesRegex(SandboxError, "cannot confirm"),
            ):
                backend.end(self.plan())

    def test_docker_does_not_promise_an_end_after_a_crash(self) -> None:
        self.assertNotIn(Protection.CRASH, Container("docker", "image", {}).protections)
        self.assertIn(Protection.CRASH, Container("/usr/bin/podman", "image", {}).protections)

    def test_a_container_refuses_what_would_change_the_meaning_of_an_option(self) -> None:
        odd = Mount(self.workspace, Path("/data,readonly=false"), False)
        with self.assertRaisesRegex(SandboxError, "comma"):
            Container("podman", "image", {}).launch(self.plan(mounts=(odd,)))
        with self.assertRaisesRegex(SandboxError, "line break"):
            Container("podman", "image", {}).launch(self.plan(environment={"A": "x\nB=y"}))


class DiskWatchTest(SandboxTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = 0.0

    def watch(self, **limits: int) -> DiskWatch:
        return DiskWatch([self.workspace], dataclasses.replace(SMALL, **limits), lambda: self.now)  # type: ignore[arg-type]

    def test_what_was_there_before_does_not_count(self) -> None:
        (self.workspace / "old").write_bytes(b"x" * 6 * MEGABYTE)
        watch = self.watch()
        self.now += 10
        self.assertFalse(watch.exceeded())
        (self.workspace / "new").write_bytes(b"x" * 5 * MEGABYTE)
        self.assertFalse(watch.exceeded(), "it rests between two scans")
        self.now += 10
        self.assertTrue(watch.exceeded())

    def test_a_hard_link_counts_once(self) -> None:
        watch = self.watch()
        (self.workspace / "file").write_bytes(b"x" * 3 * MEGABYTE)
        os.link(self.workspace / "file", self.workspace / "again")
        self.now += 10
        self.assertFalse(watch.exceeded())

    def test_an_almost_full_disk_ends_the_run_at_once(self) -> None:
        self.assertTrue(self.watch(keep_free=1 << 60).exceeded())


class ModuleTest(unittest.TestCase):
    def test_scripts_that_run_apart_import_nothing_of_the_project(self) -> None:
        folder = Path(__file__).parents[2] / "src" / "astronous" / "safety" / "sandbox"
        for name in ("launcher.py", "relay.py"):
            answer = subprocess.run(
                [sys.executable, "-I", "-S", "-c", f"import runpy; runpy.run_path({str(folder / name)!r})"]
            )
            self.assertEqual(answer.returncode, 0)


if __name__ == "__main__":
    unittest.main()

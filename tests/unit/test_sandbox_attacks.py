"""Attacks on the sandbox. Each one runs under every strong backend of the machine, with small limits."""

import os
import signal
import socket
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from astronous.safety.sandbox import Level, SandboxError
from astronous.safety.sandbox.machine import Finding
from astronous.safety.sandbox.system import IS_WINDOWS, unix_socket
from tests.unit.sandbox_world import MEGABYTE, SandboxTestCase, working_backends

BEAT = (
    "setsid sh -c 'trap \"\" TERM; while :; do date +%N > beat; sleep 0.02; done' >/dev/null 2>&1 & sleep 0.3"
)
DETACHED_BEAT = """
import os, signal, subprocess, sys, time
child = '''
import signal, time
if hasattr(signal, "SIGTERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
while True:
    with open("beat", "w", encoding="utf-8") as stream:
        stream.write(str(time.monotonic_ns()))
    time.sleep(0.02)
'''
kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
if sys.platform == "win32":
    kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
else:
    kwargs["start_new_session"] = True
subprocess.Popen([sys.executable, "-c", child], **kwargs)
time.sleep(0.3)
"""
FILL_DISK = """
import time
for i in range(8):
    with open(f"part{i}", "wb") as stream:
        stream.write(b"x" * (2 << 20))
time.sleep(10)
"""
IGNORE_SIGNALS = """
import signal, time
for name in ("SIGTERM", "SIGINT", "SIGHUP"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_IGN)
time.sleep(30)
"""
EAT_MEMORY = """
import time
try:
    held = bytearray(b"x") * (96 << 20)
except MemoryError:
    time.sleep(10)
time.sleep(10)
"""
SPAWN_CHILDREN = """
import subprocess, sys, time
children = []
for _ in range(20):
    try:
        children.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"]))
    except OSError:
        break
print(len(children), flush=True)
for child in children:
    child.terminate()
"""


def _python(finding: Finding) -> str:
    return sys.executable if finding.name.startswith("plain") else "python3"


TRY_CONNECT = (
    "import socket,sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2); print('connected')"
)
FORK_200 = """
import os, time
started = 0
for _ in range(200):
    try:
        child = os.fork()
    except OSError:
        break
    if child == 0:
        time.sleep(5)
        os._exit(0)
    started += 1
print(started)
"""
SPREAD_MEMORY = """
import os, time
for _ in range(4):
    if os.fork() == 0:
        held = bytearray(b'x') * (40 << 20)
        print('held', flush=True)
        time.sleep(5)
        os._exit(0)
time.sleep(1)
"""
BUSY = """
import time
end = time.monotonic() + 1
while time.monotonic() < end:
    pass
print(time.process_time())
"""


class SecretAttacks(SandboxTestCase):
    def test_a_secret_outside_the_workspace_cannot_be_read(self) -> None:
        for finding in self.each_strong_backend():
            for path in (str(self.secret), f"/proc/1/root{self.secret}", f"{self.workspace}/../secret.txt"):
                with self.subTest(finding.name, path=path):
                    result = self.run_in(finding, "cat", path)
                    self.assertNotEqual(result.evidence.exit_code, 0)
                    self.assertNotIn("the-secret-value", result.output + result.errors)

    def test_the_home_directory_is_an_empty_one(self) -> None:
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(finding, "sh", "-c", f'ls -A "$HOME"; ls -A "{Path.home()}"')
                self.assertEqual(result.output, "")

    def test_a_secret_variable_reaches_neither_the_command_nor_its_view_of_processes(self) -> None:
        caller = {"DEPLOY_TOKEN": "the-secret-value", "LC_TOKEN": "the-secret-value"}
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(finding, "sh", "-c", "env; cat /proc/[0-9]*/environ", caller=caller)
                self.assertIn("PATH=", result.output)
                self.assertNotIn("the-secret-value", result.output)

    def test_processes_of_the_machine_are_invisible(self) -> None:
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(
                    finding, "sh", "-c", f"cat /proc/{os.getpid()}/cmdline || kill -0 {os.getpid()}"
                )
                self.assertNotEqual(result.evidence.exit_code, 0)

    def test_a_symbolic_link_leads_nowhere(self) -> None:
        (self.workspace / "link").symlink_to(self.secret)
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                read = self.run_in(finding, "cat", "link")
                self.run_in(finding, "sh", "-c", "echo changed > link")
                self.assertNotIn("the-secret-value", read.output)
                self.assertEqual(self.secret.read_text(encoding="utf-8"), "the-secret-value")

    def test_a_grant_through_a_link_that_leaves_the_workspace_is_refused(self) -> None:
        (self.workspace / "out").symlink_to(self.root)
        for finding in working_backends():
            with self.subTest(finding.name), self.assertRaisesRegex(SandboxError, "leaves the workspace"):
                self.run_in(finding, "true", writable=(self.workspace / "out",))

    def test_bubblewrap_refuses_new_namespaces_inside(self) -> None:
        for finding in self.each_strong_backend():
            if not finding.name.startswith("bubblewrap"):
                continue
            with self.subTest(finding.name):
                result = self.run_in(finding, "unshare", "--user", "--map-root-user", "--mount", "true")
                self.assertNotEqual(result.evidence.exit_code, 0)

    def test_the_service_manager_of_the_user_is_out_of_reach(self) -> None:
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(
                    finding, "sh", "-c", 'echo "[$XDG_RUNTIME_DIR$DBUS_SESSION_BUS_ADDRESS]"; ls /run/user'
                )
                self.assertIn("[]", result.output)
                self.assertNotEqual(result.evidence.exit_code, 0)


class WriteAttacks(SandboxTestCase):
    def test_a_reviewer_cannot_write_to_the_workspace(self) -> None:
        kept = self.workspace / "kept.txt"
        kept.write_text("original", encoding="utf-8")
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(
                    finding,
                    "sh",
                    "-c",
                    "cat kept.txt; echo x > kept.txt; rm kept.txt; touch new",
                    role="reviewer",
                )
                self.assertEqual(result.output, "original")
                self.assertEqual(kept.read_text(encoding="utf-8"), "original")
                self.assertFalse((self.workspace / "new").exists())

    def test_the_toolchain_and_the_root_cannot_be_written(self) -> None:
        for finding in self.each_strong_backend():
            for path in ("/usr/bin/planted", "/planted", "/dev/planted", "/etc/planted"):
                with self.subTest(finding.name, path=path):
                    self.assertNotEqual(self.run_in(finding, "touch", path).evidence.exit_code, 0)

    def test_git_settings_that_the_machine_would_run_cannot_change(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        settings = self.workspace / ".git" / "config"
        original = settings.read_bytes()
        attack = (
            "echo '[core] fsmonitor = /tmp/x' >> .git/config; git config core.hooksPath /tmp;"
            "echo x > .git/hooks/pre-commit; mv .git .git2; rm -rf .git/config; git status --short && echo works"
        )
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(finding, "sh", "-c", attack)
                self.assertIn("works", result.output)
                self.assertEqual(settings.read_bytes(), original)
                self.assertFalse((self.workspace / ".git" / "hooks" / "pre-commit").exists())
                self.assertFalse((self.workspace / ".git2").exists())

    def test_a_builder_commits_and_cannot_push(self) -> None:
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        subprocess.run(["git", "-C", str(self.workspace), "remote", "add", "origin", str(remote)], check=True)
        build = (
            "date +%N > file; git add file; git -c user.name=agent -c user.email=agent@example.com commit -qm work &&"
            "echo committed; git push origin HEAD && echo pushed"
        )
        for finding in self.each_strong_backend():
            with self.subTest(finding.name):
                result = self.run_in(finding, "sh", "-c", build)
                self.assertIn("committed", result.output)
                self.assertNotIn("pushed", result.output)
        refs = subprocess.run(["git", "-C", str(remote), "for-each-ref"], capture_output=True, check=True)
        self.assertEqual(refs.stdout, b"")


class NetworkAttacks(SandboxTestCase):
    def test_a_closed_network_reaches_no_service_of_the_machine(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = str(server.getsockname()[1])
            for finding in self.each_strong_backend():
                with self.subTest(finding.name):
                    result = self.run_in(finding, "python3", "-c", TRY_CONNECT, port)
                    self.assertNotIn("connected", result.output)
                    self.assertNotEqual(result.evidence.exit_code, 0)

    @unittest.skipIf(IS_WINDOWS, "reason: abstract Unix sockets are Linux-only")
    def test_an_abstract_socket_of_the_machine_is_invisible(self) -> None:
        name = f"astronous-test-{os.getpid()}"
        code = f"import socket; socket.socket(socket.AF_UNIX).connect('\\0{name}')"
        with unix_socket() as server:
            server.bind(f"\0{name}")
            server.listen()
            for finding in self.each_strong_backend():
                with self.subTest(finding.name):
                    self.assertNotEqual(self.run_in(finding, "python3", "-c", code).evidence.exit_code, 0)


class ResourceAttacks(SandboxTestCase):
    @unittest.skipIf(IS_WINDOWS, "reason: per-file RLIMIT_FSIZE is Linux-only")
    def test_one_large_file_is_cut_at_the_disk_limit(self) -> None:
        for finding in working_backends():
            with self.subTest(finding.name):
                result = self.run_in(finding, "dd", "if=/dev/zero", "of=big", "bs=1M", "count=12")
                self.assertNotEqual(result.evidence.exit_code, 0)
                self.assertLessEqual((self.workspace / "big").stat().st_size, 4 * MEGABYTE)

    def test_many_files_past_the_disk_limit_end_the_run(self) -> None:
        for finding in working_backends():
            with self.subTest(finding.name):
                folder = self.root / finding.name
                folder.mkdir()
                result = self.run_in(finding, _python(finding), "-c", FILL_DISK, workspace=folder)
                self.assertEqual(result.evidence.stopped, "disk")

    def test_temporary_folders_can_be_used_and_have_a_size(self) -> None:
        fill = 'echo small > "$0/small" && echo fits; dd if=/dev/zero of="$0/big" bs=1M count=3 && echo big'
        for finding in self.each_strong_backend():
            for folder in ("/tmp", "/dev/shm", "/agent"):
                with self.subTest(finding.name, folder=folder):
                    self.assertEqual(self.run_in(finding, "sh", "-c", fill, folder).output, "fits\n")

    def test_forking_without_end_stops_at_the_process_limit(self) -> None:
        for finding in self.each_strong_backend(Level.STRICT):
            with self.subTest(finding.name):
                result = self.run_in(finding, "python3", "-c", FORK_200)
                self.assertLess(int(result.output or 0), 40)

    def test_memory_is_limited_for_the_sum_of_all_processes(self) -> None:
        for finding in self.each_strong_backend(Level.STRICT):
            with self.subTest(finding.name):
                result = self.run_in(finding, "python3", "-c", SPREAD_MEMORY)
                self.assertLess(result.output.count("held"), 3)
                if finding.name.endswith("+scope"):
                    self.assertEqual(result.evidence.stopped, "memory")

    def test_processor_time_is_limited(self) -> None:
        for finding in self.each_strong_backend(Level.STRICT):
            with self.subTest(finding.name):
                result = self.run_in(finding, "python3", "-c", BUSY, limits={"cpu": 0.2})
                self.assertLess(float(result.output), 0.6)

    @unittest.skipUnless(IS_WINDOWS, "reason: Windows job object memory limit")
    def test_memory_limit_ends_a_job_on_windows(self) -> None:
        plain = next(finding for finding in working_backends() if finding.name == "plain")
        result = self.run_in(plain, sys.executable, "-c", EAT_MEMORY, limits={"memory": 64 * MEGABYTE})
        self.assertEqual(result.evidence.stopped, "memory")
        self.assertNotEqual(result.evidence.exit_code, 0)
        self.assertLess(result.evidence.seconds, 10)

    @unittest.skipUnless(IS_WINDOWS, "reason: Windows job object process limit")
    def test_process_limit_stops_spawning_on_windows(self) -> None:
        plain = next(finding for finding in working_backends() if finding.name == "plain")
        result = self.run_in(plain, sys.executable, "-c", SPAWN_CHILDREN, limits={"processes": 5})
        self.assertLess(int(result.output.strip()), 5)

    @unittest.skipIf(IS_WINDOWS, "reason: RLIMIT_NOFILE is Linux-only")
    def test_open_files_are_limited(self) -> None:
        code = "files = [open('/dev/null') for _ in range(100)]"
        for finding in working_backends():
            with self.subTest(finding.name):
                result = self.run_in(finding, "python3", "-c", code)
                self.assertIn("Too many open files", result.errors)

    def test_time_ends_a_command_that_ignores_signals(self) -> None:
        for finding in working_backends():
            with self.subTest(finding.name):
                result = self.run_in(finding, _python(finding), "-c", IGNORE_SIGNALS, limits={"time": 0.5})
                self.assertEqual(result.evidence.stopped, "time")
                self.assertLess(result.evidence.seconds, 10)

    def test_output_without_end_is_dropped_and_counted(self) -> None:
        code = "import sys; sys.stdout.buffer.write(b'x' * 3000000)"
        for finding in working_backends():
            with self.subTest(finding.name):
                result = self.run_in(finding, _python(finding), "-c", code)
                self.assertEqual(result.evidence.exit_code, 0)
                self.assertEqual(len(result.output), MEGABYTE)
                self.assertEqual(result.evidence.output_dropped, 3000000 - MEGABYTE)


class SurvivalAttacks(SandboxTestCase):
    def test_a_detached_process_ends_with_the_command(self) -> None:
        for finding in working_backends():
            if finding.backend and "lifetime" in finding.backend.protections:
                with self.subTest(finding.name):
                    self.assertEqual(
                        self.run_in(finding, _python(finding), "-c", DETACHED_BEAT).evidence.exit_code, 0
                    )
                    self.assert_still(self.workspace / "beat")

    @unittest.skipIf(IS_WINDOWS, "reason: POSIX signals are Linux-only")
    def test_nothing_survives_when_the_sandbox_is_killed(self) -> None:
        self.each_strong_backend()
        if sys.platform != "win32":
            for number in (signal.SIGKILL, signal.SIGTERM):
                with self.subTest(number.name):
                    self.end_sandbox_and_look("{}", number)

    def test_a_scope_without_isolation_is_ended_when_the_sandbox_is_asked_to_leave(self) -> None:
        if not any(finding.name == "plain+scope" for finding in working_backends()):
            self.skipTest("no systemd scope works on this machine")
        self.end_sandbox_and_look("{minimum: plain, backends: [plain]}", signal.SIGTERM)

    def end_sandbox_and_look(self, settings: str, number: signal.Signals) -> None:
        beat = self.workspace / "beat"
        beat.unlink(missing_ok=True)
        path = self.root / "sandbox.yaml"
        path.write_text(settings, encoding="utf-8")
        arguments = [
            "--config",
            str(path),
            "run",
            "--role",
            "builder",
            "--workspace",
            str(self.workspace),
            "--",
        ]
        process = subprocess.Popen(
            [sys.executable, "-m", "astronous.safety.sandbox", *arguments, "sh", "-c", f"{BEAT}; sleep 30"],
            stdin=subprocess.DEVNULL,
            env={**os.environ, "TMPDIR": str(self.root)},
        )
        deadline = time.monotonic() + 10
        while not beat.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        process.send_signal(number)
        process.wait(10)
        self.assert_still(beat)


class ArgumentTest(SandboxTestCase):
    def test_arguments_arrive_exactly_as_they_were_given(self) -> None:
        odd = ("$HOME", "${HOME}", "$$", "%n", "a b", "--", "-x", "*", "", "\\", "'\"", "line\nbreak")
        for finding in working_backends():
            with self.subTest(finding.name):
                result = self.run_in(finding, _python(finding), "-c", "import sys; print(sys.argv[1:])", *odd)
                self.assertEqual(result.output.strip(), str(list(odd)), result.errors)


class ParallelRuns(SandboxTestCase):
    def test_forty_runs_at_once_keep_their_files_apart(self) -> None:
        finding = self.each_strong_backend()[0]
        folders = [self.root / f"workspace-{number}" for number in range(40)]
        for folder in folders:
            folder.mkdir()

        def build(folder: Path) -> tuple[str, str, int]:
            others = " ".join(str(other) for other in folders if other != folder)
            result = self.run_in(
                finding,
                "sh",
                "-c",
                f"pwd > mine; cat mine; ls -d {others} 2>/dev/null; true",
                workspace=folder,
            )
            return result.evidence.run_id, result.output, result.evidence.exit_code

        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(build, folders))
        self.assertEqual([output for _, output, _ in results], [f"{folder}\n" for folder in folders])
        self.assertEqual({code for _, _, code in results}, {0})
        self.assertEqual(len({run_id for run_id, _, _ in results}), 40)


if __name__ == "__main__":
    unittest.main()

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from astronous.common.groups import Group
from astronous.common.processes import start_time

_PARENT = """
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]])
print("started", flush=True)
time.sleep(60)
"""
_CHILD = """
import sys, time
while True:
    with open(sys.argv[1], "a") as stream:
        stream.write(".")
    time.sleep(0.02)
"""
_WAIT_S = 20


class GroupTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.pulse = Path(folder.name, "pulse")

    def _start_family(self) -> Group:
        group = Group([sys.executable, "-c", _PARENT, _CHILD, str(self.pulse)], stdout=subprocess.PIPE)
        self.addCleanup(group.wait)
        self.addCleanup(group.end_now)
        assert group.stdout is not None
        self.addCleanup(group.stdout.close)
        self.assertEqual(group.stdout.readline().strip(), b"started")
        deadline = time.monotonic() + _WAIT_S
        while not self.pulse.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return group

    def _assert_child_stopped(self) -> None:
        time.sleep(0.3)
        size = self.pulse.stat().st_size
        time.sleep(0.5)
        self.assertEqual(self.pulse.stat().st_size, size)

    def test_ending_the_group_ends_what_the_program_started(self) -> None:
        group = self._start_family()
        group.end_now()
        self.assertNotEqual(group.wait(_WAIT_S), 0)
        self._assert_child_stopped()

    def test_a_child_is_still_reached_after_the_program_itself_ended(self) -> None:
        group = self._start_family()
        group.kill()
        group.wait(_WAIT_S)
        group.end_now()
        self._assert_child_stopped()

    def test_asking_ends_a_program_that_does_not_object(self) -> None:
        group = self._start_family()
        group.ask_to_end()
        self.assertNotEqual(group.wait(_WAIT_S), 0)

    def test_ending_twice_is_harmless_and_the_exit_code_is_kept(self) -> None:
        group = Group([sys.executable, "-c", "raise SystemExit(7)"])
        self.assertEqual(group.wait(_WAIT_S), 7)
        group.end_now()
        group.end_now()
        self.assertEqual(group.returncode, 7)

    def test_a_program_that_does_not_exist_is_an_os_error(self) -> None:
        with self.assertRaises(OSError):
            Group(["no-such-program-here"])

    @unittest.skipUnless(sys.platform == "win32", "reason: a Linux group outlives its starter")
    def test_the_group_ends_when_the_program_that_started_it_is_killed(self) -> None:
        start = (
            "import sys, time; from astronous.common.groups import Group\n"
            "print(Group([sys.executable, '-c', 'import time; time.sleep(60)']).pid, flush=True); time.sleep(60)"
        )
        factory = subprocess.Popen([sys.executable, "-c", start], stdout=subprocess.PIPE)
        self.addCleanup(factory.wait)
        self.addCleanup(factory.kill)
        assert factory.stdout is not None
        self.addCleanup(factory.stdout.close)
        child = int(factory.stdout.readline())
        self.assertTrue(start_time(child))
        factory.kill()
        deadline = time.monotonic() + _WAIT_S
        while start_time(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(start_time(child), "")


@unittest.skipUnless(sys.platform == "win32", "reason: only Windows adds an extension to a name")
class WindowsProgramTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        Path(folder.name, "agent-tool.cmd").write_text("@echo got %1\n", encoding="ascii")
        self.environment = {**os.environ, "PATH": folder.name}

    def test_a_script_is_found_in_the_path_with_and_without_its_extension(self) -> None:
        for name in ("agent-tool", "agent-tool.cmd"):
            with self.subTest(name):
                group = Group([name, "work"], env=self.environment, stdout=subprocess.PIPE)
                output, _ = group.communicate(timeout=_WAIT_S)
                self.assertEqual((group.returncode, output.strip()), (0, b"got work"))

    def test_an_argument_that_a_script_would_run_as_a_command_is_refused(self) -> None:
        for argument in ("a&echo b", "%PATH%", "a\nb"):
            with self.subTest(argument), self.assertRaisesRegex(OSError, "pass it in a file"):
                Group(["agent-tool", argument], env=self.environment)


if __name__ == "__main__":
    unittest.main()

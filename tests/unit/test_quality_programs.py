"""Starting, waiting for and ending the outside programs of the checks, with whatever those start."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from astronous.common.commands import split_command
from astronous.common.groups import Group
from astronous.common.programs import end_group, run_captured, wait_for
from astronous.quality.programs import visible_variables
from tests.unit.programs_world import ends_soon, python

FAMILY = """
import subprocess, sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(child.pid, flush=True)
"""


class EndTest(unittest.TestCase):
    def start(self, code: str) -> Group:
        group = Group(python(code), stdout=subprocess.PIPE)
        assert group.stdout is not None
        self.addCleanup(group.stdout.close)
        self.addCleanup(end_group, group)
        return group

    def first_line(self, group: Group) -> str:
        assert group.stdout is not None
        return group.stdout.readline().decode().strip()

    def test_a_program_that_ignores_the_request_is_ended_with_its_children(self) -> None:
        ignore = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)"
        group = self.start(f"{ignore}\n{FAMILY}\ntime.sleep(60)")
        child = int(self.first_line(group))
        end_group(group, 0.3)
        self.assertIsNotNone(group.returncode)
        self.assertTrue(ends_soon(child))

    @unittest.skipIf(sys.platform == "win32", "reason: Windows cannot ask a program without a window")
    def test_a_program_gets_its_time_to_end_by_itself(self) -> None:
        tidy = "import signal, sys, time; signal.signal(signal.SIGTERM, lambda *_: sys.exit(7))"
        group = self.start(f"{tidy}\nprint('ready', flush=True); time.sleep(60)")
        self.first_line(group)
        end_group(group, 10)
        self.assertEqual(group.returncode, 7)

    def test_waiting_ends_at_the_limit_or_with_the_program(self) -> None:
        self.assertIsNone(wait_for(self.start("import time; time.sleep(60)"), 0.3))
        self.assertEqual(wait_for(self.start("raise SystemExit(3)"), 30), 3)


class CapturedTest(unittest.TestCase):
    def test_both_outputs_the_input_and_the_exit_code_are_kept(self) -> None:
        echo = "import sys; print(len(sys.stdin.read())); sys.exit('wrong')"
        done = run_captured(python(echo), 30, b"x" * 300_000)
        self.assertEqual(
            (done.returncode, done.stdout.strip(), done.stderr.strip()), (1, b"300000", b"wrong")
        )

    def test_a_late_program_is_ended_with_the_child_that_holds_its_pipes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            note = Path(folder, "child")
            write = f"open({str(note)!r}, 'w').write(str(child.pid))"
            started = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                run_captured(python(f"{FAMILY}\n{write}\nchild.wait()"), 2)
            self.assertLess(time.monotonic() - started, 20)
            self.assertTrue(ends_soon(int(note.read_text())))

    def test_a_missing_program_is_an_os_error(self) -> None:
        with self.assertRaises(OSError):
            run_captured(["no-such-program-here"], 5)


class CommandTest(unittest.TestCase):
    def test_quotes_group_words_and_a_number_sign_is_no_comment(self) -> None:
        self.assertEqual(split_command("""run 'a b' "c d"e #1"""), ["run", "a b", "c de", "#1"])
        with self.assertRaises(ValueError):
            split_command("run 'open")

    def test_a_backslash_is_part_of_a_path_on_windows_and_an_escape_elsewhere(self) -> None:
        expected = [r"C:\tools\run.exe", "a"] if sys.platform == "win32" else ["C:toolsrun.exe", "a"]
        self.assertEqual(split_command(r"C:\tools\run.exe a"), expected)


class VariablesTest(unittest.TestCase):
    def test_only_named_variables_and_those_of_the_system_pass(self) -> None:
        environ = {"PATH": "p", "SYSTEMROOT": "s", "TEMP": "t", "USERPROFILE": "u", "SECRET": "x"}
        self.assertEqual(
            visible_variables(("PATH", "LANG"), environ), {"PATH": "p", "SYSTEMROOT": "s", "TEMP": "t"}
        )
        self.assertEqual(visible_variables(("HOME",), environ)["USERPROFILE"], "u")

    def test_python_starts_with_nothing_but_the_variables_of_the_system(self) -> None:
        code = "import random, socket, tempfile; tempfile.gettempdir()"
        done = run_captured(python(code), 30, env=visible_variables((), os.environ))
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()

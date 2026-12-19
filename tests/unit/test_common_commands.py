import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from astronous.common.commands import shown_on_windows, startable, without_env
from astronous.common.programs import run_text

_ONLY_ON_WINDOWS = unittest.skipUnless(
    sys.platform == "win32", "reason: only Windows starts scripts with cmd"
)


class WithoutEnvTest(unittest.TestCase):
    def test_variables_move_from_the_command_to_the_environment(self) -> None:
        command = ["env", "PYTHONPATH=.", "MODE=a=b", "python", "check.py"]
        self.assertEqual(
            without_env(command, {"PATH": "p"}),
            (["python", "check.py"], {"PATH": "p", "PYTHONPATH": ".", "MODE": "a=b"}),
        )

    def test_two_dashes_end_the_variables(self) -> None:
        self.assertEqual(without_env(("env", "--", "A=1"), {}), (["A=1"], {}))

    def test_another_command_is_not_touched(self) -> None:
        command, environment = ["python", "A=1"], {"B": "2"}
        self.assertEqual(without_env(command, environment), (command, environment))

    def test_a_program_gets_the_variables_on_every_system(self) -> None:
        show = "import os; print(os.environ['MODE'])"
        done = run_text(["env", "MODE=fast", sys.executable, "-c", show], 30)
        self.assertEqual((done.returncode, done.stdout), (0, "fast\n"), done.stderr)


class ShownTest(unittest.TestCase):
    def test_a_windows_path_is_written_with_slashes(self) -> None:
        self.assertEqual(shown_on_windows([r"C:\tools\run.exe", "src"]), "C:/tools/run.exe src")

    def test_words_a_shell_would_change_are_quoted(self) -> None:
        self.assertEqual(shown_on_windows(["run", "$HOME", "it's"]), "run '$HOME' 'it''s'")

    def test_a_quoted_program_is_called(self) -> None:
        self.assertEqual(shown_on_windows([r"C:\a b\run.exe"]), "& 'C:/a b/run.exe'")


class StartableTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.script = self.folder / "tool.cmd"
        self.script.write_text("@echo off\r\necho got %1\r\n", encoding="utf-8")

    @unittest.skipIf(sys.platform == "win32", "reason: Windows needs the file of the program")
    def test_other_systems_get_the_command_as_it_is(self) -> None:
        self.assertEqual(startable(("tool", "a&b")), ["tool", "a&b"])

    @_ONLY_ON_WINDOWS
    def test_a_script_on_the_path_is_found_without_its_extension(self) -> None:
        command = startable(["tool", "a"], None, {"PATH": str(self.folder)})
        done = subprocess.run(command, check=True, capture_output=True, text=True)
        self.assertEqual(done.stdout.strip(), "got a")

    @_ONLY_ON_WINDOWS
    def test_a_script_in_the_working_folder_is_not_taken_for_a_program(self) -> None:
        before = Path.cwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.folder)
        self.assertEqual(startable(["tool"], self.folder, {"PATH": str(before)}), ["tool"])

    @_ONLY_ON_WINDOWS
    def test_a_script_never_gets_what_cmd_would_run(self) -> None:
        for argument in ("a&calc", "%PATH%", "a|b", "a\nb"):
            with self.subTest(argument), self.assertRaisesRegex(OSError, "pass it in a file"):
                startable([str(self.script), argument])

    @_ONLY_ON_WINDOWS
    def test_a_command_windows_cannot_take_is_refused_with_the_reason(self) -> None:
        with self.assertRaisesRegex(OSError, "longer than 8190"):
            startable([str(self.script), "a" * 9000])
        with self.assertRaisesRegex(OSError, "longer than 32766"):
            startable([sys.executable, "a" * 33000])


if __name__ == "__main__":
    unittest.main()

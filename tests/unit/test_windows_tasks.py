"""Tests for packaging/astronous-tasks.ps1 against the real Windows Task Scheduler."""

import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "packaging" / "astronous-tasks.ps1"
POWERSHELL = "powershell.exe"
_WAIT_S = 30.0

_FAKE_PROGRAM = """
import os, sys
print(f"args={' '.join(sys.argv[1:])} home={os.environ.get('ASTRONOUS_HOME', '')}", flush=True)
print("stderr-check", file=sys.stderr, flush=True)
"""


def _run_powershell(args: list[str], timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    command = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *args]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=timeout)


def _export_task_xml(task_name: str) -> ET.Element:
    done = _run_powershell(["-Command", f"Export-ScheduledTask -TaskName '{task_name}'"])
    if done.returncode != 0:
        raise AssertionError(f"Export-ScheduledTask failed for {task_name}: {done.stderr}")
    return ET.fromstring(done.stdout)


def _find_element(root: ET.Element, suffix: str) -> ET.Element | None:
    for element in root.iter():
        if element.tag.endswith(suffix):
            return element
    return None


def _find_text(root: ET.Element, suffix: str) -> str | None:
    element = _find_element(root, suffix)
    return None if element is None else element.text


@unittest.skipUnless(sys.platform == "win32", "reason: Windows Task Scheduler is only available on Windows")
class WindowsTasksTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.home_dir = base / "factory home with spaces"
        self.bin_dir = base / "bin with spaces"
        self.bin_dir.mkdir(parents=True)
        self.prefix = f"AstronousTest-{uuid.uuid4().hex[:8]}"
        self.machine = "machine-a"
        self.coordinator_task = f"{self.prefix}-Coordinator"
        self.worker_task = f"{self.prefix}-Worker-{self.machine}"
        self.command_path = self._create_fake_command()
        self.addCleanup(self._remove_tasks)

    def _create_fake_command(self) -> Path:
        script_path = self.bin_dir / "fake_astronous.py"
        script_path.write_text(_FAKE_PROGRAM, encoding="utf-8")
        wrapper_path = self.bin_dir / "astronous.cmd"
        wrapper_path.write_text(
            f'@echo off\r\n"{sys.executable}" "{script_path}" %*\r\nexit /b %ERRORLEVEL%\r\n',
            encoding="utf-8",
        )
        return wrapper_path

    def _run_script(self, action: str, *extra: str) -> subprocess.CompletedProcess[str]:
        return _run_powershell(
            [
                "-File",
                str(SCRIPT),
                action,
                "-Machine",
                self.machine,
                "-HomeDir",
                str(self.home_dir),
                "-TaskPrefix",
                self.prefix,
                *extra,
            ]
        )

    def _remove_tasks(self) -> None:
        self._run_script("remove")

    def _wait_for_log(self, log_path: Path, expected: str) -> str:
        deadline = time.monotonic() + _WAIT_S
        content = ""
        while time.monotonic() < deadline:
            if log_path.exists():
                content = log_path.read_text(encoding="utf-8", errors="replace")
                if expected in content:
                    return content
            time.sleep(0.25)
        raise AssertionError(f"expected {expected!r} in {log_path}, got {content!r}")

    def test_register_status_and_remove_without_admin_rights(self) -> None:
        registered = self._run_script("register", "-Command", str(self.command_path))
        self.assertEqual(registered.returncode, 0, registered.stderr)
        self.assertIn(self.coordinator_task, registered.stdout)
        self.assertIn(self.worker_task, registered.stdout)

        status = self._run_script("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn(f"{self.coordinator_task}: Ready", status.stdout)
        self.assertIn(f"{self.worker_task}: Ready", status.stdout)

        for task_name in (self.coordinator_task, self.worker_task):
            xml = _export_task_xml(task_name)
            self.assertEqual(_find_text(xml, "LogonType"), "InteractiveToken")
            # Task Scheduler omits <RunLevel> when it is the default LeastPrivilege.
            self.assertIn(_find_text(xml, "RunLevel"), (None, "LeastPrivilege"))
            logon_trigger = _find_element(xml, "LogonTrigger")
            self.assertIsNotNone(logon_trigger)
            assert logon_trigger is not None
            self.assertTrue(_find_text(logon_trigger, "UserId"))
            restart = _find_element(xml, "RestartOnFailure")
            self.assertIsNotNone(restart)
            assert restart is not None
            self.assertEqual(_find_text(restart, "Interval"), "PT1M")
            self.assertEqual(_find_text(restart, "Count"), "999")
            arguments = _find_text(xml, "Arguments") or ""
            self.assertIn("-WindowStyle Hidden", arguments)
            self.assertIn(str(self.home_dir), arguments)

        removed = self._run_script("remove")
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertIn(f"removed {self.coordinator_task}", removed.stdout)
        self.assertIn(f"removed {self.worker_task}", removed.stdout)

        after = self._run_script("status")
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertIn(f"{self.coordinator_task}: not registered", after.stdout)
        self.assertIn(f"{self.worker_task}: not registered", after.stdout)
        self.assertFalse((self.home_dir / "tasks" / f"{self.coordinator_task}.ps1").exists())
        self.assertFalse((self.home_dir / "tasks" / f"{self.worker_task}.ps1").exists())

    def test_tasks_run_with_spaces_in_paths_and_write_logs_to_factory_home(self) -> None:
        registered = self._run_script("register", "-Command", str(self.command_path), "-StartNow")
        self.assertEqual(registered.returncode, 0, registered.stderr)

        logs_dir = self.home_dir / "logs"
        coordinator_out = self._wait_for_log(logs_dir / "coordinator.out.log", f"home={self.home_dir}")
        self.assertIn("args=start", coordinator_out)
        self._wait_for_log(logs_dir / "coordinator.err.log", "stderr-check")

        worker_out = self._wait_for_log(logs_dir / f"worker-{self.machine}.out.log", f"home={self.home_dir}")
        self.assertIn(f"args=worker {self.machine}", worker_out)
        self._wait_for_log(logs_dir / f"worker-{self.machine}.err.log", "stderr-check")


if __name__ == "__main__":
    unittest.main()

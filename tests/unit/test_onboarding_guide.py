"""The five-minute guide of docs/modules/onboarding.md, run literally."""

import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "modules" / "onboarding.md"
BLOCK = re.compile(r"```sh\n(.*?)```", re.DOTALL)
EXIT = re.compile(r"#\s*exits (\d+)\s*$")


def five_minutes() -> list[str]:
    text = GUIDE.read_text(encoding="utf-8")
    section = text.split("## Five minutes", 1)[1].split("\n## ", 1)[0]
    return BLOCK.findall(section)


class GuideTest(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "reason: runs Linux sh blocks of onboarding.md with bash")
    def test_every_command_of_the_guide_runs_as_written_and_ends_as_described(self) -> None:
        blocks = five_minutes()
        self.assertGreaterEqual(len(blocks), 5)
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            (work / "bin").mkdir()
            (work / "bin" / "python").symlink_to(sys.executable)
            program = work / "bin" / "astronous"
            program.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m astronous.cli "$@"\n')
            program.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{work / 'bin'}:{os.environ['PATH']}",
                "PYTHONPATH": str(ROOT / "src"),
                "ASTRONOUS_HOME": str(work / "home"),
            }
            for block in blocks:
                expected = int(match.group(1)) if (match := EXIT.search(block.strip())) else 0
                done = subprocess.run(
                    ["bash", "-c", block],
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                self.assertEqual(done.returncode, expected, f"{block}\n{done.stdout}\n{done.stderr}")
            self.assertTrue((work / "home" / "astronous.yaml").is_file())
            self.assertIn("web-shop", (work / "home" / "astronous.yaml").read_text())

    @unittest.skipUnless(sys.platform == "win32", "reason: runs Windows onboarding commands in PowerShell")
    def test_windows_onboarding_commands_run_in_powershell(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            bin_dir = work / "bin"
            bin_dir.mkdir()
            shim = bin_dir / "astronous.cmd"
            shim.write_text(f'@"{sys.executable}" -m astronous.cli %*\r\n', encoding="utf-8")
            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                "PYTHONPATH": str(ROOT / "src"),
                "ASTRONOUS_HOME": str(work / "home"),
            }
            steps = [
                ("astronous --help", 0),
                (f"$env:ASTRONOUS_HOME = '{work / 'init-home'}'; astronous init; astronous validate", 0),
                (f"$env:ASTRONOUS_HOME = '{work / 'init-home'}'; astronous doctor", 1),
                (
                    "New-Item -ItemType Directory -Force web-shop\\scripts | Out-Null; "
                    "Set-Content web-shop\\scripts\\check.ps1 'Write-Output tests-pass'",
                    0,
                ),
                ("astronous add web-shop --repository ssh://git.example/web-shop.git", 0),
                ("astronous add web-shop --repository ssh://git.example/web-shop.git --yes", 0),
                ("astronous check web-shop --allow-run", 0),
                ("astronous doctor", 1),
                ("astronous validate", 0),
                (
                    f"powershell -NoProfile -ExecutionPolicy Bypass -File "
                    f"'{ROOT / 'packaging' / 'astronous-tasks.ps1'}' status -Machine machine-a",
                    0,
                ),
            ]
            for command, expected in steps:
                done = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", command],
                    cwd=work,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=90,
                )
                self.assertEqual(done.returncode, expected, f"{command}\n{done.stdout}\n{done.stderr}")
            self.assertTrue((work / "init-home" / "astronous.yaml").is_file())
            config_text = (work / "home" / "astronous.yaml").read_text(encoding="utf-8")
            self.assertIn("web-shop", config_text)
            self.assertIn("scripts/check.ps1", config_text)

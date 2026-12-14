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
                    ["bash", "-c", block], cwd=work, env=env, capture_output=True, text=True, timeout=90
                )
                self.assertEqual(done.returncode, expected, f"{block}\n{done.stdout}\n{done.stderr}")
            self.assertTrue((work / "home" / "astronous.yaml").is_file())
            self.assertIn("web-shop", (work / "home" / "astronous.yaml").read_text())

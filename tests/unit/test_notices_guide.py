"""The five-minute guide of notices, run literally: every shell block must succeed and print what the text block says."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE_SECTION = re.compile(r"^## Five minutes\n(.*?)^## ", re.DOTALL | re.MULTILINE)
BLOCK = re.compile(r"```(sh|text)\n(.*?)```", re.DOTALL)


def run_guide(page: Path) -> list[tuple[str, str]]:
    section = GUIDE_SECTION.search(page.read_text(encoding="utf-8"))
    assert section is not None, f"{page} has no 'Five minutes' section"
    pairs: list[tuple[str, str]] = []
    script, expected = ["set -euo pipefail"], []
    for kind, body in BLOCK.findall(section.group(1)):
        if kind == "sh":
            script.append(f"echo '@@BLOCK {len(pairs) + len(expected)}'\n{body}")
            expected.append("")
        else:
            expected[-1] = body
    with tempfile.TemporaryDirectory() as folder:
        env = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
        }
        env.pop("ASTRONOUS_HOME", None)
        done = subprocess.run(
            ["bash", "-c", "\n".join(script)], cwd=folder, env=env, capture_output=True, text=True, timeout=60
        )
    assert done.returncode == 0, done.stderr
    outputs = done.stdout.split("@@BLOCK ")[1:]
    return [(expectation, output) for expectation, output in zip(expected, outputs, strict=True)]


class GuideTest(unittest.TestCase):
    def test_the_five_minute_guide_runs_and_prints_what_it_says(self) -> None:
        for expectation, output in run_guide(ROOT / "docs" / "modules" / "notices.md"):
            for line in filter(None, expectation.splitlines()):
                self.assertIn(line.strip(), output)


if __name__ == "__main__":
    unittest.main()

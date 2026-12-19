"""Runs the "Five minutes" section of a module page literally, on POSIX and with Git for Windows. It judges no output."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE_SECTION = re.compile(r"^## Five minutes\n(.*?)^## ", re.DOTALL | re.MULTILINE)
BLOCK = re.compile(r"```(sh|text)\n(.*?)```", re.DOTALL)


def run_guide(page: Path) -> list[tuple[str, str]]:
    """Run every shell block in one script. Return, for each, what the page says it prints and what it printed."""
    section = GUIDE_SECTION.search(page.read_text(encoding="utf-8"))
    assert section is not None, f"{page} has no 'Five minutes' section"
    script, expected = ["set -euo pipefail"], []
    for kind, body in BLOCK.findall(section.group(1)):
        if kind == "sh":
            script.append(f"echo '@@BLOCK {len(expected)}'\n{body}")
            expected.append("")
        else:
            expected[-1] = body
    with tempfile.TemporaryDirectory() as folder:
        env = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        }
        env.pop("ASTRONOUS_HOME", None)
        done = run_shell("\n".join(script), Path(folder), env)
    assert done.returncode == 0, done.stderr or done.stdout
    outputs = done.stdout.split("@@BLOCK ")[1:]
    return list(zip(expected, outputs, strict=True))


def run_shell(script: str, folder: Path, env: Mapping[str, str]) -> "subprocess.CompletedProcess[str]":
    with tempfile.TemporaryDirectory() as beside:
        # In a file, because the bash of Git for Windows takes backslashes out of a script given as an argument.
        guide = Path(beside, "guide.sh")
        guide.write_text(script, encoding="utf-8", newline="\n")
        command = [bash(), str(guide)]
        return subprocess.run(command, cwd=folder, env=env, capture_output=True, encoding="utf-8", timeout=60)


def bash() -> str:
    """Return the shell that types the commands of a page."""
    if sys.platform != "win32":
        return "bash"
    # The `bash` found first on Windows can be the one of WSL, which does not see this Python.
    git = shutil.which("git")
    assert git is not None, "Git for Windows is needed to run a guide"
    return str(Path(git).resolve().parent.parent / "bin" / "bash.exe")

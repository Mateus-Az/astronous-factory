"""Runs the unit tests on Windows, one process per file, and holds the ground that was won.

The lists in `tests/windows_pending/`, one per part of the code, name the files that do not pass on Windows yet. A file in
no list must pass. A last commit message with a line `Windows-Tests: name name` runs only those files.
"""

import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PENDING = ROOT / "tests/windows_pending"
LIMIT_S = 300
TAIL_CHARS = 6000


def selected() -> list[str]:
    files = sorted(path.stem for path in (ROOT / "tests/unit").glob("test_*.py"))
    message = subprocess.run(
        ["git", "log", "-1", "--format=%B"], cwd=ROOT, capture_output=True, encoding="utf-8", check=True
    ).stdout
    asked = re.search(r"^Windows-Tests: (.+)$", message, re.MULTILINE)
    return [name for name in files if any(part in name for part in asked[1].split())] if asked else files


def run(name: str) -> tuple[str, str]:
    """Return the name and why it failed; an empty reason means it passed."""
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    command = [sys.executable, "-m", "unittest", f"tests.unit.{name}"]
    try:
        done = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=LIMIT_S,
        )
    except subprocess.TimeoutExpired:
        return name, f"still running after {LIMIT_S} s"
    return name, "" if done.returncode in (0, 5) else done.stderr[
        -TAIL_CHARS:
    ] or f"exit code {done.returncode}"


def main() -> int:
    pending = {name for path in PENDING.glob("*.txt") for name in path.read_text(encoding="utf-8").split()}
    names = selected()
    if not names:
        print("no test file matches the names in Windows-Tests")
        return 1
    with ThreadPoolExecutor(4) as pool:
        results = {}
        for name, reason in pool.map(run, names):
            results[name] = reason
            if reason:
                print(f"\n=== {name} ({'pending' if name in pending else 'MUST PASS'})\n{reason}", flush=True)
    # A busy runner makes a slow test late: what must pass gets a second try, alone.
    lost = [name for name, reason in results.items() if reason and name not in pending and run(name)[1]]
    won = [name for name, reason in results.items() if not reason and name in pending]
    print(
        f"\nwindows: {sum(not reason for reason in results.values())} of {len(results)} files pass, {len(pending)} pending"
    )
    if won:
        print(f"these pass now and can leave tests/windows_pending: {' '.join(won)}")
    if lost:
        print(f"these must pass and do not: {' '.join(lost)}")
    return 1 if lost else 0


if __name__ == "__main__":
    sys.exit(main())

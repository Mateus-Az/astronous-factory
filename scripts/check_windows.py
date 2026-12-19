"""Runs the tests on Windows, one process per file: all of them, or the suites named as arguments.

A last commit message with a line `Windows-Tests: name name` runs only the files that have one of these in their name.
"""

import compileall
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUITES = ("unit", "integration", "e2e")
LIMIT_S = {"unit": 300, "integration": 300, "e2e": 900}
AT_ONCE = 4
SCENES_AT_ONCE = 1
"""Every end-to-end file runs a whole factory and waits for it only so long, so two at once make each other late."""
TAIL_CHARS = 12_000
NO_TESTS = 5
"""What `unittest` answers when every test of a file was skipped or none was found."""


def selected(suites: list[str]) -> list[str]:
    """Return the modules to run. Suites without a match are fine as long as another suite has one."""
    files = [path for suite in SUITES for path in sorted((ROOT / "tests" / suite).glob("test_*.py"))]
    message = subprocess.run(
        ["git", "log", "-1", "--format=%B"], cwd=ROOT, capture_output=True, encoding="utf-8", check=True
    ).stdout
    asked = re.search(r"^Windows-Tests: (.+)$", message, re.MULTILINE)
    if asked:
        files = [path for path in files if any(part in path.stem for part in asked[1].split())]
        if not files:
            sys.exit("no test file matches the names in Windows-Tests")
    return [f"tests.{path.parent.name}.{path.stem}" for path in files if path.parent.name in suites]


def run(name: str) -> str:
    """Return why the module failed, or an empty text when it passed."""
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    limit_s = LIMIT_S[name.split(".")[1]]
    try:
        done = subprocess.run(
            [sys.executable, "-m", "unittest", name],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=limit_s,
        )
    except subprocess.TimeoutExpired as late:
        raw = late.stderr or ""
        told = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        return f"still running after {limit_s} s\n{told[-TAIL_CHARS:]}"
    if done.returncode in (0, NO_TESTS):
        return ""
    return done.stderr[-TAIL_CHARS:] or f"exit code {done.returncode}"


def main(suites: list[str]) -> int:
    unknown = set(suites) - set(SUITES)
    if unknown:
        sys.exit(f"no suite is called {', '.join(sorted(unknown))}; there are {', '.join(SUITES)}")
    names = selected(suites or list(SUITES))
    # The scenes start hundreds of programs that may not write compiled files, and each one would compile the factory.
    compileall.compile_dir(ROOT / "src", quiet=1)
    with ThreadPoolExecutor(SCENES_AT_ONCE if "e2e" in suites else AT_ONCE) as pool:
        failed = []
        for name, reason in zip(names, pool.map(run, names), strict=True):
            if reason:
                failed.append(name)
                print(f"\n=== {name}\n{reason}", flush=True)
    # A busy runner makes a slow test late, so a file that failed gets a second try, alone.
    lost = []
    for name in failed:
        reason = run(name)
        if reason:
            lost.append(name)
            print(f"\n=== {name}, alone\n{reason}", flush=True)
        else:
            print(f"\n=== {name} passes alone", flush=True)
    print(f"\nwindows: {len(names) - len(lost)} of {len(names)} files pass")
    if lost:
        print(f"these do not: {' '.join(lost)}")
    return 1 if lost else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

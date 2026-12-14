"""Runs the tests of the invented shop at one commit, in the request and answer format of the merge train."""

import json
import re
import subprocess
import sys


def main() -> None:
    request = json.load(sys.stdin)
    command = [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-t", "."]
    done = subprocess.run(command, cwd=request["worktree"], capture_output=True, text=True, check=False)
    failures = re.findall(r"^(?:FAIL|ERROR): (\w+)", done.stderr, re.MULTILINE)
    print(json.dumps({"status": "tests_failed" if done.returncode else "passed", "failures": failures}))


if __name__ == "__main__":
    main()

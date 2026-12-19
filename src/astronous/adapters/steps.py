"""Runs the steps of a command job in order, in one process group, and writes down each result.

It runs alone, as `python -I steps.py <folder>`, so that the steps go on when the worker restarts. Besides the
standard library it loads only `common`. `plan.json` lists commands that are already complete; the results go to `results.jsonl`.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    # `-I` leaves only the standard library in reach. This installation goes last, so it hides nothing.
    sys.path.append(str(Path(__file__).resolve().parents[2]))

from astronous.common.commands import startable

PLAN = "plan.json"
RESULTS = "results.jsonl"
FAILED = 1
NOT_LAUNCHED = 2


def main(folder: Path) -> int:
    """Run the plan. After a step fails its other variants still run, and later steps are listed as skipped."""
    plan = json.loads((folder / PLAN).read_text(encoding="utf-8"))
    worst, broken_at = 0, len(plan)
    with (folder / RESULTS).open("a", encoding="utf-8") as results:
        for item in plan:
            result = _skip() if item["order"] > broken_at else _run(item["command"])
            if result["status"] not in ("passed", "skipped"):
                broken_at = item["order"]
                worst = max(worst, NOT_LAUNCHED if result["status"] == "launch" else FAILED)
            line = {"name": item["name"], "variant": item["variant"], **result}
            results.write(json.dumps(line) + "\n")
            results.flush()
    return worst


def _skip() -> dict[str, Any]:
    return {"status": "skipped", "exit_code": None, "duration_s": 0.0, "start": 0, "end": 0}


def _run(command: list[str]) -> dict[str, Any]:
    start, began = _output_size(), time.monotonic()
    try:
        found = startable(command, Path.cwd())
        exit_code = subprocess.run(found, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT).returncode
        status = "passed" if exit_code == 0 else "failed"
    except OSError as error:
        sys.stdout.buffer.write(f"could not start {command[0]}: {error}\n".encode("utf-8", "replace"))
        sys.stdout.flush()
        exit_code, status = None, "launch"
    duration = round(time.monotonic() - began, 3)
    return {
        "status": status,
        "exit_code": exit_code,
        "duration_s": duration,
        "start": start,
        "end": _output_size(),
    }


def _output_size() -> int:
    return os.fstat(sys.stdout.fileno()).st_size


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))

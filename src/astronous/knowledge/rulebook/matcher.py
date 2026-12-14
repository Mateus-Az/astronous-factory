"""Looks for patterns in the lines of a change, in a process of its own.

Why a process: a regular expression can take exponential time, and Python can interrupt one only in a main thread.
Run by path with `python -I`, so it uses the standard library only and nothing of the project is imported.
"""

import json
import re
import sys
from collections.abc import Iterator
from typing import Any

MAX_HITS = 50
"""Places reported for each rule; the first ones are enough to fix it."""

if sys.platform == "win32":
    import subprocess

    def _run_timed(
        job: dict[str, Any], files: dict[str, list[tuple[int, str]]], seconds: float
    ) -> dict[str, Any]:
        # `_sre` holds the GIL while backtracking, so only a separate process can be stopped on time on Windows.
        needed = {path: files[path] for path in job["paths"]}
        payload = json.dumps({"job": job, "files": needed}).encode()
        process = subprocess.Popen(
            [sys.executable, "-I", __file__, "--one"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        try:
            out, _ = process.communicate(payload, timeout=seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return {"slow": True}
        if process.returncode != 0:
            raise RuntimeError(f"matcher exited with {process.returncode}")
        return dict(json.loads(out))

else:
    import signal
    from types import FrameType

    def _stop(number: int, frame: FrameType | None) -> None:
        raise TimeoutError

    def _run_timed(job: dict[str, Any], files: dict[str, list[tuple[int, str]]], seconds: float) -> dict[str, Any]:
        signal.signal(signal.SIGALRM, _stop)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            return {"hits": _search(job, files)}
        except TimeoutError:
            return {"slow": True}
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)


def answer(request: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield one answer for each job: the places found, or `slow` when its time ended."""
    files = request["files"]
    seconds = request["seconds"]
    for job in request["jobs"]:
        yield {"rule": job["rule"], **_run_timed(job, files, seconds)}


def _search(job: dict[str, Any], files: dict[str, list[tuple[int, str]]]) -> list[tuple[str, int | None]]:
    pattern = re.compile(job["pattern"])
    hits: list[tuple[str, int | None]] = []
    for path in job["paths"]:
        lines = [number for number, text in files[path] if pattern.search(text)]
        if job["kind"] == "forbid":
            hits += [(path, number) for number in lines]
        elif not lines:
            hits.append((path, None))
        if len(hits) >= MAX_HITS:
            break
    return hits[:MAX_HITS]


if __name__ == "__main__":
    if "--one" in sys.argv[1:]:
        one = json.load(sys.stdin)
        print(json.dumps({"hits": _search(one["job"], one["files"])}), flush=True)
    else:
        for line in answer(json.load(sys.stdin)):
            print(json.dumps(line), flush=True)

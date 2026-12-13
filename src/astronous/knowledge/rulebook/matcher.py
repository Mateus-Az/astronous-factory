"""Looks for patterns in the lines of a change, in a process of its own.

Why a process: a regular expression can take exponential time, and Python can interrupt one only in a main thread.
Run by path with `python -I`, so it uses the standard library only and nothing of the project is imported.
"""

import json
import re
import signal
import sys
from collections.abc import Iterator
from types import FrameType
from typing import Any

MAX_HITS = 50
"""Places reported for each rule; the first ones are enough to fix it."""


def answer(request: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield one answer for each job: the places found, or `slow` when its time ended."""
    signal.signal(signal.SIGALRM, _stop)
    files = request["files"]
    for job in request["jobs"]:
        signal.setitimer(signal.ITIMER_REAL, request["seconds"])
        try:
            found: dict[str, Any] = {"hits": _search(job, files)}
        except TimeoutError:
            found = {"slow": True}
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
        yield {"rule": job["rule"], **found}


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


def _stop(number: int, frame: FrameType | None) -> None:
    raise TimeoutError


if __name__ == "__main__":
    for line in answer(json.load(sys.stdin)):
        print(json.dumps(line), flush=True)

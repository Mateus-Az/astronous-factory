"""Looks for patterns in the lines of a change, in a process of its own.

Why a process: a regular expression can take exponential time, and Python can interrupt one only in a main thread.
Run by path with `python -I`, so it uses the standard library only and nothing of the project is imported.
Windows has no alarm to interrupt a search, so there `answer` runs in one more process, which is ended when it is late.
"""

import json
import re
import sys
from collections.abc import Iterator
from typing import Any

MAX_HITS = 50
"""Places reported for each rule; the first ones are enough to fix it."""
_WORKER = "--worker"


def answer(request: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield one answer for each job: the places found, or `slow` when its time ended."""
    files = request["files"]
    for job in request["jobs"]:
        _set_alarm(request["seconds"])
        try:
            found: dict[str, Any] = {"hits": _search(job, files)}
        except TimeoutError:
            found = {"slow": True}
        finally:
            _set_alarm(0)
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


if sys.platform == "win32":
    import queue
    import subprocess
    import threading
    from typing import IO

    def _set_alarm(seconds: float) -> None:
        """Do nothing: the process that asked ends this one when it is late."""

    def _answer_in_time(request: dict[str, Any]) -> Iterator[dict[str, Any]]:
        waiting = request["jobs"]
        while waiting:
            judged = 0
            for found in _until_slow({**request, "jobs": waiting}):
                judged += 1
                yield found
            waiting = waiting[judged:]

    def _until_slow(request: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Yield the answers of a new process. The first late one ends it, and the jobs after it need another."""
        worker = subprocess.Popen(
            [sys.executable, "-I", __file__, _WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert worker.stdin and worker.stdout
        lines: queue.SimpleQueue[bytes] = queue.SimpleQueue()
        threading.Thread(target=_pass_lines, args=(worker.stdout, lines), daemon=True).start()
        try:
            with worker.stdin as given:
                given.write(json.dumps(request).encode())
            lines.get()  # It has started, which is not part of the time of a pattern.
            for job in request["jobs"]:
                try:
                    line = lines.get(timeout=request["seconds"])
                except queue.Empty:
                    yield {"rule": job["rule"], "slow": True}
                    return
                if not line:
                    raise RuntimeError("the process that looks for patterns ended early")
                yield json.loads(line)
        finally:
            worker.kill()
            worker.wait()

    def _pass_lines(source: IO[bytes], lines: queue.SimpleQueue[bytes]) -> None:
        for line in source:
            lines.put(line)
        lines.put(b"")

else:
    import signal
    from types import FrameType

    def _set_alarm(seconds: float) -> None:
        """Interrupt the search after `seconds`; zero takes the last request back."""
        signal.signal(signal.SIGALRM, _stop)
        signal.setitimer(signal.ITIMER_REAL, seconds)

    def _stop(number: int, frame: FrameType | None) -> None:
        raise TimeoutError

    _answer_in_time = answer


if __name__ == "__main__":
    asked = json.load(sys.stdin)
    if _WORKER in sys.argv:
        print("started", flush=True)
    for one in answer(asked) if _WORKER in sys.argv else _answer_in_time(asked):
        print(json.dumps(one), flush=True)

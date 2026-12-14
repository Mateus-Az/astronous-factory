"""Runs a real coordinator in a process of its own and plays the people around it: who asks for work and who approves."""

import json
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from astronous.cli.client import CoordinatorError, connect
from tests.load.factory import OWNER, Size, describe, write_home
from tests.load.measure import Gauge, wait_until

AREAS_PER_PROJECT = 100
"""Requests that share an area wait for each other, so this also tries the queue of those that cannot start."""


class Driver:
    """Use it in a `with` block: leaving it ends the coordinator."""

    def __init__(
        self,
        size: Size,
        folder: Path,
        start: list[str],
        repository: str,
        profile: Path | None = None,
        environment: dict[str, str] | None = None,
    ) -> None:
        self.size, self.home, self.cycles = size, folder / "home", folder / "cycles.txt"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.url = f"http://127.0.0.1:{probe.getsockname()[1]}"
        port = int(self.url.rpartition(":")[2])
        loaded = write_home(self.home, describe(size, start, repository, environment or {}), port)
        self.client = connect(loaded.configuration.factory)
        self.requests = [f"r-{number:05d}" for number in range(size.requests)]
        self._profile = [str(profile)] if profile else []
        self._is_over = threading.Event()

    def __enter__(self) -> "Driver":
        command = [sys.executable, "-m", "tests.load.serve", str(self.home), str(self.cycles), *self._profile]
        self._process = subprocess.Popen(command)
        self.gauge = Gauge(self._process.pid)
        if not wait_until(lambda: self._answers() or self._process.poll() is not None, 30):
            raise RuntimeError("the coordinator did not start")
        return self

    def __exit__(self, *_: object) -> None:
        self._is_over.set()
        self.gauge.stop()
        self._process.send_signal(signal.SIGTERM)
        self._process.wait(30)

    def submit_all(self) -> float:
        """Send every request; return how many the coordinator stored per second."""
        begun = time.monotonic()
        with ThreadPoolExecutor(8) as people:
            list(people.map(self._submit, range(len(self.requests))))
        return len(self.requests) / (time.monotonic() - begun)

    def land_all(self, patience_s: float) -> bool:
        """Approve what is asked until every request is on its target branch."""
        person = threading.Thread(target=self._answer_questions, daemon=True)
        person.start()
        try:
            return wait_until(self._all_landed, patience_s)
        finally:
            self._is_over.set()
            person.join()

    def _submit(self, number: int) -> None:
        projects = self.size.projects
        body = {
            "request_id": self.requests[number],
            "project": f"project-{number % projects + 1:02d}",
            "title": f"Change number {number}",
            "text": "Change one thing.",
            "done_when": "the checks pass",
            "areas": [f"area-{number // projects % AREAS_PER_PROJECT}"],
            "risk": "low",
        }
        self.client.post("requests", body=body)

    def _answer_questions(self) -> None:
        """Approve every batch, and let work that gave up try again."""
        while not self._is_over.wait(0.5):
            for question in self.client.get("questions")["items"]:
                answer = "approve" if question["purpose"] == "approve_batch" else "retry"
                body = {"answer": answer, "by": OWNER, "basis": question["basis"]}
                try:
                    self.client.post("questions", question["id"], "answer", body=body)
                except CoordinatorError:
                    # What it was about changed in the meantime; it is asked again when it matters.
                    continue

    def _answers(self) -> bool:
        try:
            return bool(self.client.get("status"))
        except CoordinatorError:
            return False

    def _all_landed(self) -> bool:
        stages = self.client.get("status")["requests"]
        print(f"{time.strftime('%H:%M:%S')} {json.dumps(stages)}", file=sys.stderr, flush=True)
        time.sleep(2.0)
        return bool(stages.get("main", 0) == len(self.requests))

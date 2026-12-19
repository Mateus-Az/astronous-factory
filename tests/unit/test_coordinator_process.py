"""`astronous start` as a process of its own: it takes a worker, and an interrupt ends it without a traceback."""

import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml

import astronous
from astronous.worker.client import Address, Connection, UnreachableError
from tests.unit.test_coordinator_operator import make_document

PATIENCE_S = 30.0
INTERRUPT: int = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
"""Windows never delivers SIGTERM to another program; Ctrl+Break is what reaches a group of its console."""


class CoordinatorProcessTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        for name in ("worker", "operator"):
            (self.home / name).write_text(f"secret-of-the-{name}", encoding="utf-8")
            (self.home / name).chmod(0o600)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        document = make_document()
        document["factory"]["listen"] = f"127.0.0.1:{self.port}"
        (self.home / "astronous.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")

    def start(self) -> "subprocess.Popen[bytes]":
        source = str(Path(astronous.__file__).parents[1])
        environment = {**os.environ, "ASTRONOUS_HOME": str(self.home), "PYTHONPATH": source}
        with (self.home / "out").open("wb") as out, (self.home / "errors").open("wb") as errors:
            process = subprocess.Popen(
                [sys.executable, "-m", "astronous.cli", "start"],
                cwd=self.home,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=errors,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def said(self, stream: str) -> str:
        return (self.home / stream).read_text(encoding="utf-8", errors="replace")

    def join(self, process: "subprocess.Popen[bytes]") -> tuple[Connection, str]:
        address = Address.parse(f"http://127.0.0.1:{self.port}")
        link = Connection(address, "secret-of-the-worker", "machine-a")
        self.addCleanup(link.close)
        body = {"boot_id": "boot", "worker_version": "1", "measured": {}, "holding": []}
        deadline = time.monotonic() + PATIENCE_S
        while True:
            try:
                return link, link.join(body)["worker_session"]
            except UnreachableError:
                if process.poll() is not None or time.monotonic() > deadline:
                    self.fail(f"the coordinator does not answer:\n{self.said('errors')}")
                time.sleep(0.05)

    def test_the_command_takes_a_worker_and_ends_at_an_interrupt_without_a_traceback(self) -> None:
        process = self.start()
        link, session = self.join(process)
        # A second call on the kept connection, as a worker makes its heartbeats.
        self.assertIn("accepted", link.sync({"worker_session": session, "measured": {}, "holding": []}))
        process.send_signal(INTERRUPT)
        self.assertEqual(process.wait(PATIENCE_S), 0, self.said("errors"))
        self.assertNotIn("Traceback", self.said("errors"))
        self.assertIn("coordinator stopped", self.said("out"))

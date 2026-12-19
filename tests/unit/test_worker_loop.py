"""The worker against a small pretend coordinator on loopback: claims, heartbeats, restarts and lost leases."""

import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.adapters.process import attach
from astronous.common.errors import AstronousError, ConfigError
from astronous.common.processes import start_time
from astronous.safety.loop_guard import LoopGuard, StateStore, load_config
from astronous.worker.client import Address, Connection, UnreachableError
from astronous.worker.facts import RepositoryWatch
from astronous.worker.folders import JobFolders
from astronous.worker.lease import boot_clock
from astronous.worker.loop import Machine, MachineLostError
from astronous.worker.observer import Observer
from astronous.worker.service import WorkerSettings, _loop_guard, build, run
from astronous.worker.workspace import Repositories
from tests.unit.test_common_access import let_everyone_read

SECRET = "worker-secret"
SOURCE = Path(__file__).parents[2] / "src"


class PretendCoordinator:
    """Grants the jobs it was given, accepts every result and remembers what it was told."""

    def __init__(self) -> None:
        self.jobs: list[dict[str, Any]] = []
        self.granted: dict[str, str] = {}
        self.results: list[dict[str, Any]] = []
        self.evidence: dict[str, bytes] = {}
        self.syncs: list[dict[str, Any]] = []
        self.claims: list[dict[str, Any]] = []
        self.joins: list[dict[str, Any]] = []
        self.orders: dict[str, Any] = {}
        self.errors: list[tuple[int, str]] = []
        self.replaced = False
        self.adapters: dict[str, Any] = {}
        self.boot = "boot-1"
        self.lease_s = 300.0
        self.capacity: dict[str, float] = {"agent": 2}
        self.lock = threading.Lock()
        server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        server.daemon_threads = True
        server.handle_error = lambda *_: None
        self.server = server
        self.url = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def answer(self, action: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            if self.errors:
                status, code = self.errors.pop(0)
                return status, {"error": {"code": code, "message": "no", "fix": ""}}
            if self.replaced and action != "join":
                return 409, {"error": {"code": "session_replaced", "message": "no", "fix": ""}}
            return 200, getattr(self, f"_{action}")(body)

    def _join(self, body: dict[str, Any]) -> dict[str, Any]:
        self.joins.append(body)
        held = {item["key"]: item["token"] for item in body["holding"]}
        keep = [key for key, token in held.items() if self.granted.get(key) == token]
        machine = {"capacity": self.capacity, "keep_free": {}, "wrap": []}
        return {
            "worker_session": f"session-{len(self.joins)}",
            "coordinator_boot": self.boot,
            "lease_s": self.lease_s,
            "heartbeat_s": 0.05,
            "keep": keep,
            "stop": sorted(set(held) - set(keep)),
            "settings": {"machine": machine, "adapters": self.adapters, "accounts": {}},
            "settings_hash": "settings-1",
        }

    def _claim(self, body: dict[str, Any]) -> dict[str, Any]:
        self.claims.append(body)
        if not self.jobs:
            self.lock.release()
            time.sleep(0.05)
            self.lock.acquire()
        fitting = [job for job in self.jobs if job["spec"]["uses"]["agent"] <= body["free"].get("agent", 0)]
        for job in fitting[:1]:
            self.jobs.remove(job)
            self.granted[job["key"]] = job["token"]
        return {"jobs": fitting[:1]}

    def _sync(self, body: dict[str, Any]) -> dict[str, Any]:
        self.syncs.append(body)
        self.results += body["results"]
        orders, self.orders = self.orders, {}
        return {"lease_s": self.lease_s, "accepted": [item["key"] for item in body["results"]], **orders}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        coordinator = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert self.headers["Authorization"] == f"Bearer {SECRET}"
                action = self.path.rsplit("/", 1)[1]
                self.reply(*coordinator.answer(action, body))

            def do_PUT(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                sha256 = self.path.rsplit("/", 1)[1]
                assert hashlib.sha256(body).hexdigest() == sha256
                coordinator.evidence[sha256] = body
                self.reply(201, {})

            def reply(self, status: int, answer: dict[str, Any]) -> None:
                payload = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_: object) -> None:
                pass

        return Handler


class LoopCase(unittest.TestCase):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        directory = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.addCleanup(self.end_processes)
        self.secret = self.home / "secret"
        self.secret.write_text(SECRET)
        self.secret.chmod(0o600)
        self.source = self.home / "source"
        self.source.mkdir()
        self.run_git("init", "--quiet", "--initial-branch=main")
        (self.source / "a.txt").write_text("a\n")
        self.run_git("add", ".")
        self.run_git("commit", "--quiet", "--message", "first")
        self.commit = self.run_git("rev-parse", "HEAD")
        self.coordinator = PretendCoordinator()
        self.addCleanup(self.coordinator.close)
        self.signals = self.home / "signals"
        self.signals.mkdir()

    def end_processes(self) -> None:
        """A closing worker leaves its jobs running on purpose; the tests must not."""
        for folder in self.home.glob("worker/*/work/*/process"):
            process = attach(folder)
            if process is not None:
                process.stop(0)

    def run_git(self, *arguments: str) -> str:
        identity = ("-c", "user.name=test", "-c", "user.email=test@localhost")
        command = ["git", "-C", str(self.source), *identity, *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def job(self, name: str, script: str, **spec: Any) -> dict[str, Any]:
        fields = {
            "kind": "command",
            "subject": f"request/{name}",
            "project": "web-shop",
            "uses": {"agent": 1},
            "timeout_s": 60,
            "steps": [{"name": "check", "command": ["sh", "-c", script, "sh", str(self.signals)]}],
            "workspace": {"repository": str(self.source), "start_commit": self.commit},
            **spec,
        }
        job = {"key": f"key-{name}", "token": f"token-{name}", "spec": fields}
        self.coordinator.jobs.append(job)
        return job

    def settings(self) -> WorkerSettings:
        return WorkerSettings("machine-a", self.coordinator.url, self.secret, self.home)

    def work(self) -> threading.Event:
        """Run a worker in a thread until the returned event is set, or the test ends."""
        stop = threading.Event()
        self.failure: list[BaseException] = []

        def body() -> None:
            try:
                run(self.settings(), stop)
            except AstronousError as error:
                self.failure.append(error)

        thread = threading.Thread(target=body, daemon=True)
        thread.start()
        self.worker = thread

        def close() -> None:
            stop.set()
            thread.join(10)

        self.addCleanup(close)
        return stop

    def until(self, condition: Callable[[], Any], seconds: float = 15.0) -> None:
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                raise AssertionError("the condition did not become true in time")
            time.sleep(0.01)


class LoopGuardSettingsTest(unittest.TestCase):
    def test_the_limits_of_the_owner_reach_the_worker(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            root = home / "worker" / "here"
            self.assertEqual(_loop_guard(root)._config.stall_minutes, 25)
            (home / "config").mkdir()
            (home / "config" / "loop_guard.yaml").write_text("stall_minutes: 60\n", encoding="utf-8")
            self.assertEqual(_loop_guard(root)._config.stall_minutes, 60)


class OwnerFilesTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        (self.home / "config").mkdir()

    def parts(self) -> Any:
        return build(self.home / "worker" / "here")[1]

    def test_the_digest_settings_of_the_owner_reach_the_worker(self) -> None:
        own = self.home / "config" / "output_digest.yaml"
        own.write_text("max_lines: 7\n", encoding="utf-8")
        self.assertEqual(self.parts().tools.digest.max_lines, 7)
        for wrong in ("max_lines: 0\n", "max_line: 7\n"):
            own.write_text(wrong, encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, r"config[/\\]output_digest\.yaml"):
                self.parts()

    def test_the_secret_rules_of_the_owner_reach_the_worker(self) -> None:
        own = self.home / "config" / "secrets_gate.yaml"
        own.write_text("max_file_mb: 7\n", encoding="utf-8")
        self.assertEqual(self.parts().tools.gate.settings.max_file_bytes, 7 * 2**20)
        for wrong in ("max_file_mb: 0\n", "disabled_rules: 5\n", "rules: [{name: x}]\n"):
            own.write_text(wrong, encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, r"config[/\\]secrets_gate\.yaml"):
                self.parts()


class ServiceTest(LoopCase):
    def test_work_is_claimed_run_and_returned_with_its_evidence(self) -> None:
        self.job("r-1", "echo proof >proof.txt", files="proof.txt")
        self.work()
        self.until(lambda: self.coordinator.results)
        result = self.coordinator.results[0]
        self.assertEqual(
            (result["token"], result["status"], result["cause"]), ("token-r-1", "finished", "ok")
        )
        (item,) = result["evidence"]
        self.assertEqual(self.coordinator.evidence[item["sha256"]], b"proof\n")
        self.until(lambda: not list((self.home / "worker/machine-a/work").iterdir()))

    def test_a_folder_that_somebody_holds_open_does_not_stop_the_worker(self) -> None:
        with mock.patch.object(JobFolders, "close", side_effect=PermissionError(13, "held")):
            self.job("r-1", "true")
            first = self.work()
            self.until(lambda: self.coordinator.results)
            first.set()
            self.worker.join(10)
            self.job("r-2", "true")
            self.work()
            self.until(lambda: len(self.coordinator.results) > 1)
        self.assertIn("token-r-2", {result["token"] for result in self.coordinator.results})

    def test_results_wait_until_their_evidence_is_stored(self) -> None:
        order: list[str] = []
        original = self.coordinator.answer

        def watched(action: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            if body.get("results"):
                order.append(f"result with {len(self.coordinator.evidence)} stored")
            return original(action, body)

        self.coordinator.answer = watched
        self.job("r-1", "echo proof >proof.txt", files="proof.txt")
        self.work()
        self.until(lambda: self.coordinator.results)
        self.assertEqual(order, ["result with 1 stored"])

    def test_only_free_places_are_offered(self) -> None:
        for number in range(3):
            self.job(f"r-{number}", 'touch "$1/$$"; while [ ! -e "$1/go" ]; do sleep 0.02; done')
        self.work()
        self.until(lambda: len(list(self.signals.iterdir())) == 2)
        claims = len(self.coordinator.claims)
        time.sleep(0.3)
        self.assertEqual(len(self.coordinator.claims), claims)
        self.assertEqual([claim["free"]["agent"] for claim in self.coordinator.claims][-1], 1)
        (self.signals / "go").touch()
        self.until(lambda: len(self.coordinator.results) == 3)

    def test_an_order_to_stop_ends_the_job_with_its_reason(self) -> None:
        self.job("r-1", 'touch "$1/begun"; sleep 30')
        self.work()
        self.until((self.signals / "begun").exists)
        self.coordinator.orders = {"stop": [{"key": "key-r-1", "token": "token-r-1", "reason": "cancelled"}]}
        self.until(lambda: self.coordinator.results)
        result = self.coordinator.results[0]
        self.assertEqual((result["status"], result["cause"]), ("failed", "stopped"))

    def agent_job(self, script: str, **spec: Any) -> None:
        self.coordinator.adapters["agent"] = {
            "start": ["sh", "-c", script, "sh", "{model}"],
            "events": "json_lines",
            "session": {"field": "session"},
            "quota": {"event": {"type": "limit"}, "pause": "1h"},
        }
        fields = {"adapter": "agent", "account": "account-a", "model": str(self.signals), "role": "builder"}
        self.job("r-1", "", kind="agent", access="write", **{"input": {"title": "t"}, **fields, **spec})

    def test_a_limit_pauses_the_account_and_keeps_the_session(self) -> None:
        self.agent_job("""echo '{"session":"s-1"}'; echo '{"type":"limit"}'; exit 1""")
        self.work()
        self.until(lambda: any(sync["accounts"] for sync in self.coordinator.syncs))
        (account,) = next(sync["accounts"] for sync in self.coordinator.syncs if sync["accounts"])
        self.assertEqual((account["id"], account["reason"]), ("account-a", "quota"))
        self.assertAlmostEqual(account["paused_for_s"], 3600, delta=10)
        self.until(lambda: self.coordinator.results)
        result = self.coordinator.results[0]
        self.assertEqual((result["status"], result["session"]), ("failed", "s-1"))
        self.until(lambda: not self.coordinator.syncs[-1]["accounts"])

    def test_a_message_reaches_a_running_agent_and_its_receipt_comes_back(self) -> None:
        read = f'PYTHONPATH="{SOURCE.as_posix()}" "{Path(sys.executable).as_posix()}" -P -m astronous.knowledge.messaging --root "$ASTRONOUS_MESSAGES"'
        self.agent_job(
            f'touch "$1/begun"; while [ ! -s "$1/got" ]; do {read} read agent --quiet >"$1/got"; done; sleep 30'
        )
        self.work()
        self.until((self.signals / "begun").exists)
        self.coordinator.orders = {"messages": [{"id": 7, "key": "key-r-1", "text": "Hurry up"}]}
        self.until(lambda: any(sync["receipts"] == [7] for sync in self.coordinator.syncs))
        self.assertIn("Hurry up", (self.signals / "got").read_text())

    def test_a_replaced_worker_stops_its_work_and_exits(self) -> None:
        code = "import os, sys, time; from pathlib import Path; (Path(sys.argv[1]) / 'pid').write_text(str(os.getpid())); time.sleep(30)"
        self.job(
            "r-1", "", steps=[{"name": "check", "command": [sys.executable, "-c", code, str(self.signals)]}]
        )
        self.work()
        self.until(lambda: (self.signals / "pid").exists() and (self.signals / "pid").read_text())
        self.coordinator.errors = [(409, "session_replaced")] * 3
        self.worker.join(15)
        self.assertFalse(self.worker.is_alive())
        self.assertIsInstance(self.failure[0], MachineLostError)
        self.until(lambda: not start_time(int((self.signals / "pid").read_text().strip())), 2)

    def test_a_new_coordinator_gets_accepted_results_again(self) -> None:
        self.job("r-1", "true")
        self.work()
        self.until(lambda: len(self.coordinator.results) == 1)
        self.coordinator.boot = "boot-2"
        self.coordinator.errors = [(409, "join_again")]
        self.until(lambda: len(self.coordinator.results) == 2)
        first, second = self.coordinator.results
        self.assertEqual(first, second)
        self.assertEqual(self.coordinator.joins[-1]["holding"], [{"key": "key-r-1", "token": "token-r-1"}])

    def test_a_disk_without_room_delays_the_worker_and_does_not_end_it(self) -> None:
        with mock.patch("astronous.worker.service.RETRY_S", 0.05):
            self.work()
            self.until(lambda: self.coordinator.syncs)
            with mock.patch("astronous.worker.loop.save_lease", side_effect=OSError("no space left")) as save:
                self.job("r-1", "true")
                self.until(lambda: save.call_count > 2)
            self.until(lambda: self.coordinator.results)
        self.assertTrue(self.worker.is_alive())

    def test_two_workers_of_one_machine_are_refused(self) -> None:
        self.work()
        self.until(lambda: self.coordinator.joins)
        with self.assertRaisesRegex(AstronousError, "already runs"):
            run(self.settings(), threading.Event())

    def test_a_secret_other_users_can_read_is_refused(self) -> None:
        let_everyone_read(self.secret)
        with self.assertRaisesRegex(ConfigError, "run: (chmod 600|icacls) "):
            run(self.settings(), threading.Event())

    def test_the_secret_never_reaches_a_job(self) -> None:
        os.environ["ASTRONOUS_WORKER_SECRET"] = SECRET
        self.addCleanup(os.environ.pop, "ASTRONOUS_WORKER_SECRET")
        self.job("r-1", 'env >"$1/env"')
        self.work()
        self.until(lambda: self.coordinator.results)
        self.assertNotIn(SECRET, (self.signals / "env").read_text())


class RestartTest(LoopCase):
    def test_a_killed_worker_leaves_the_job_and_the_next_one_reports_it(self) -> None:
        self.job("r-1", 'echo $$ >>"$1/begun"; while [ ! -e "$1/go" ]; do sleep 0.02; done; exit 3')
        code = (
            "import sys, threading; from pathlib import Path\n"
            "from astronous.worker.service import WorkerSettings, run\n"
            "run(WorkerSettings('machine-a', sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])), threading.Event())"
        )
        arguments = [self.coordinator.url, str(self.secret), str(self.home)]
        first = subprocess.Popen(
            [sys.executable, "-c", code, *arguments], env={**os.environ, "PYTHONPATH": str(SOURCE)}
        )
        self.addCleanup(first.wait)
        self.addCleanup(first.kill)
        self.until(lambda: (self.signals / "begun").exists() and (self.signals / "begun").read_text())
        first.kill()
        first.wait()
        self.work()
        self.until(lambda: len(self.coordinator.joins) == 2)
        (self.signals / "go").touch()
        self.until(lambda: self.coordinator.results)
        (result,) = self.coordinator.results
        self.assertEqual((result["status"], result["cause"]), ("finished", "exit"))
        self.assertEqual(result["output"]["steps"][0]["exit_code"], 3)
        self.assertEqual(len((self.signals / "begun").read_text().split()), 1)


class LeaseTest(LoopCase):
    """Drives `beat` by hand, with a clock the test moves."""

    def machine(self) -> Machine:
        self.ahead = 0.0
        machine, _ = build(self.home / "worker" / "machine-a", clock=lambda: boot_clock() + self.ahead)
        self.addCleanup(machine.jobs.abandon, 5)
        return machine

    def connect(self, url: str = "") -> Connection:
        connection = Connection(Address.parse(url or self.coordinator.url), SECRET, "machine-a")
        self.addCleanup(connection.close)
        return connection

    def test_work_ends_when_the_lease_cannot_be_renewed(self) -> None:
        code = (
            "import subprocess, sys, time; from pathlib import Path; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "(Path(sys.argv[1]) / 'child').write_text(str(p.pid)); p.wait()"
        )
        self.job(
            "r-1",
            "",
            steps=[{"name": "check", "command": [sys.executable, "-c", code, str(self.signals)]}],
            timeout_s=10_000,
        )
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        self.assertEqual(machine.claim(connection, {"agent": 2}), 1)
        self.until(lambda: (self.signals / "child").exists() and (self.signals / "child").read_text())
        unreachable = self.connect("http://127.0.0.1:1")
        with self.assertRaises(UnreachableError):
            machine.beat(unreachable)
        self.assertEqual(len(machine.jobs.holding()), 1)
        self.ahead = self.coordinator.lease_s + 1
        with self.assertRaises(UnreachableError):
            machine.beat(unreachable)
        self.until(lambda: not machine.jobs.holding(), 10)
        child_pid = int((self.signals / "child").read_text().strip())
        self.until(lambda: not start_time(child_pid), 2)

    def test_nothing_starts_without_a_lease(self) -> None:
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        self.job("r-1", 'touch "$1/begun"')
        self.ahead = self.coordinator.lease_s + 1
        machine.claim(connection, {"agent": 2})
        time.sleep(0.5)
        self.assertFalse((self.signals / "begun").exists())
        machine.beat(connection)
        self.until(lambda: not machine.jobs.holding())

    def test_a_restarted_worker_starts_nothing_the_coordinator_did_not_confirm(self) -> None:
        job = self.job("r-1", 'touch "$1/begun"')
        before, parts = build(self.home / "worker" / "machine-a")
        before.beat(self.connect())
        parts.tools.folders.create(job)
        after, connection = self.machine(), self.connect()
        after.go_on()
        time.sleep(0.5)
        self.assertFalse((self.signals / "begun").exists())
        self.coordinator.granted["key-r-1"] = "token-r-1"
        after.beat(connection)
        self.until((self.signals / "begun").exists)

    def test_a_job_the_coordinator_gave_away_is_stopped(self) -> None:
        self.job("r-1", 'touch "$1/begun"; sleep 30')
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        machine.claim(connection, {"agent": 2})
        self.until((self.signals / "begun").exists)
        self.coordinator.granted.clear()
        self.coordinator.errors = [(409, "join_again")]
        machine.beat(connection)
        machine.beat(connection)
        self.until(lambda: not machine.jobs.holding())

    def test_the_same_grant_twice_runs_once(self) -> None:
        job = self.job("r-1", 'echo run >>"$1/runs"; sleep 0.2')
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        machine.claim(connection, {"agent": 2})
        self.coordinator.jobs.append(job)
        machine.claim(connection, {"agent": 2})
        self.until(lambda: not machine.jobs.holding())
        self.assertEqual((self.signals / "runs").read_text(), "run\n")

    def test_a_changed_configuration_is_fetched_and_work_goes_on(self) -> None:
        self.job("r-1", 'touch "$1/begun"; while [ ! -e "$1/go" ]; do sleep 0.02; done')
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        machine.claim(connection, {"agent": 2})
        self.until((self.signals / "begun").exists)
        self.coordinator.capacity = {"agent": 5}
        self.coordinator.orders = {"settings_hash": "settings-2"}
        machine.beat(connection)
        self.assertFalse(machine.is_joined)
        machine.beat(connection)
        self.assertEqual(machine.free(), {"agent": 4})
        (self.signals / "go").touch()
        self.until(lambda: not machine.jobs.holding())
        machine.beat(connection)
        self.assertEqual(self.coordinator.results[0]["cause"], "ok")

    def test_a_replaced_worker_never_takes_the_machine_back(self) -> None:
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        self.coordinator.replaced = True
        machine.claim(connection, {"agent": 2})
        with self.assertRaises(MachineLostError):
            machine.beat(connection)
        self.assertEqual(len(self.coordinator.joins), 1)

    def test_the_slow_round_reports_repositories_agents_and_leftovers(self) -> None:
        machine, parts = build(self.home / "worker" / "machine-a")
        self.addCleanup(machine.jobs.abandon, 5)
        folders, connection = parts.tools.folders, self.connect()
        for name in ("r-1", "r-2"):
            job = self.job(name, "true", kind="agent", access="write")
            folders.close(folders.create(job))
        self.coordinator.jobs.clear()
        machine.beat(connection)
        commits = [{"subject": "request/r-3", "commit": self.commit}]
        machine.watch = [
            {"project": "gone", "repository": str(self.home / "gone"), "base": "main", "commits": []},
            {"project": "p", "repository": str(self.source), "base": "origin/main", "commits": commits},
        ]
        guard = LoopGuard(StateStore(self.home / "guard", time.time), load_config())
        observer = Observer(machine, parts, RepositoryWatch(parts.tools.repositories), guard, 1.0)
        observer.look()
        folders.remove_of("request/r-1")
        observer.look()
        machine.beat(connection)
        facts = {(fact["key"], fact["value"]) for fact in self.coordinator.syncs[-1]["facts"]}
        self.assertEqual(
            facts,
            {
                ("project/p/base.commit", self.commit),
                ("request/r-3/git.merged", True),
                ("request/r-1/leftovers.proven", 0),
                ("request/r-2/leftovers.proven", 1),
            },
        )

    def test_a_merge_of_somebody_else_says_nothing_new_about_open_work(self) -> None:
        self.run_git("checkout", "--quiet", "--detach")
        self.run_git("commit", "--quiet", "--allow-empty", "--message", "open work")
        commits = [{"subject": "request/r-1", "commit": self.run_git("rev-parse", "HEAD")}]
        item = {"project": "p", "repository": str(self.source), "base": "origin/main", "commits": commits}
        watch = RepositoryWatch(Repositories(self.home / "repositories"))
        before = watch.observe(item)
        self.run_git("checkout", "--quiet", "main")
        self.run_git("commit", "--quiet", "--allow-empty", "--message", "somebody else")
        after = watch.observe(item)
        self.assertNotEqual(after[0].value, before[0].value)
        self.assertEqual((after[1], after[1].value), (before[1], False))

    def test_open_requests_that_do_not_fit_together_are_told_only_when_asked(self) -> None:
        commits = []
        for number, text in enumerate(("one\n", "two\n"), 1):
            self.run_git("checkout", "--quiet", "--detach", self.commit)
            (self.source / "shared.txt").write_text(text)
            self.run_git("add", "shared.txt")
            self.run_git("commit", "--quiet", "--message", f"work {number}")
            self.run_git("branch", f"work-{number}")
            commits.append({"subject": f"request/r-{number}", "commit": self.run_git("rev-parse", "HEAD")})
        item = {"project": "p", "repository": str(self.source), "base": "origin/main", "commits": commits}
        watch = RepositoryWatch(Repositories(self.home / "repositories"))
        self.assertNotIn("collision.open", str(watch.observe(item)))
        item["collision"] = {}
        found = watch.observe(item)[-1]
        self.assertEqual(found.key, "repository/p/collision.open")
        self.assertEqual(found.value, [{"requests": ["request/r-1", "request/r-2"], "files": ["shared.txt"]}])
        with mock.patch("astronous.worker.collisions.scan") as scan:
            self.assertEqual(watch.observe(item)[-1], found)
        scan.assert_not_called()
        solved = watch.observe({**item, "commits": commits[1:]})[-1]
        self.assertEqual(solved.value, [])
        self.assertNotEqual(solved.basis, found.basis)

    def test_a_merge_is_proved_at_once_and_not_at_the_next_round(self) -> None:
        self.run_git("checkout", "--quiet", "--detach")
        self.run_git("commit", "--quiet", "--allow-empty", "--message", "second")
        tip = self.run_git("rev-parse", "HEAD")
        self.run_git("branch", "work")
        place = {"branch": "main", "start_commit": tip, "expected_base": self.commit}
        self.job("b-1", "", kind="merge", workspace={"repository": str(self.source), **place})
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        machine.claim(connection, {"agent": 2})
        # The job leaves the list before its folder is removed, and the signal comes after that.
        self.until(machine.watch_changed.is_set)
        self.assertEqual(self.run_git("rev-parse", "main"), tip)

    def test_a_malformed_job_is_answered_and_never_run(self) -> None:
        job = self.job("r-1", "true")
        del job["spec"]["timeout_s"]
        machine, connection = self.machine(), self.connect()
        machine.beat(connection)
        machine.claim(connection, {"agent": 2})
        self.until(lambda: not machine.jobs.holding())
        machine.beat(connection)
        result = self.coordinator.results[0]
        self.assertEqual((result["status"], result["cause"]), ("failed", "launch"))
        self.assertIn("timeout_s", result["output"]["reason"])


if __name__ == "__main__":
    unittest.main()

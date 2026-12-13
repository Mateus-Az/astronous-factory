"""The running coordinator over a real connection on the loopback address: who may call, and what stops and restarts."""

import hashlib
import http.client
import json
import threading
import time
import unittest
from typing import Any
from unittest import mock

from astronous.cli.client import Client
from astronous.common.errors import ConfigError, StateError
from astronous.config.model import Loaded
from astronous.coordinator.service import Coordinator, serve
from astronous.worker.client import Address, Connection, RefusedError
from tests.unit.test_coordinator_world import BASE, WorldTest, commit, make_configuration, make_result

REQUEST = {
    "project": "web-shop",
    "title": "cart",
    "text": "do it",
    "done_when": "it works",
    "request_id": "cart",
}


class Caller:
    """One kept connection with one secret."""

    def __init__(self, port: int, role: str) -> None:
        self.port = port
        self.connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.headers = {"Authorization": f"Bearer secret-of-the-{role}"}

    def call(self, method: str, path: str, body: Any = None, **headers: str) -> tuple[int, Any]:
        content = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else None
        self.connection.request(method, path, content, {**self.headers, **headers})
        response = self.connection.getresponse()
        return response.status, json.loads(response.read())


class ServerTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.coordinator = Coordinator(make_configuration(self.folder), self.folder / "home")
        self.coordinator.__enter__()
        self.addCleanup(self.coordinator.__exit__, None, None, None)
        self.operator = self.open("operator")
        self.worker = self.open("worker")

    def open(self, role: str) -> Caller:
        caller = Caller(self.coordinator.port, role)
        self.addCleanup(caller.connection.close)
        return caller

    def join(self) -> str:
        status, body = self.worker.call(
            "POST", "/v1/machines/machine-a/join", {"boot_id": "b", "measured": {}}
        )
        self.assertEqual(status, 200)
        base = {"key": "project/web-shop/base.commit", "value": BASE}
        sync = {"worker_session": body["worker_session"], "measured": {}, "facts": [base]}
        self.assertEqual(self.worker.call("POST", "/v1/machines/machine-a/sync", sync)[0], 200)
        return str(body["worker_session"])

    def test_secrets(self) -> None:
        for value in ("", "Bearer wrong", "Bearer ", "secret-of-the-operator", "Bearer sécret"):
            with self.subTest(value):
                caller = self.open("operator")
                caller.headers = {"Authorization": value.encode("latin-1")}  # type: ignore[dict-item]
                status, body = caller.call("GET", "/v1/status")
                self.assertEqual((status, body["error"]["code"]), (401, "unauthorized"))

    def test_each_secret_opens_only_its_own_routes(self) -> None:
        self.assertEqual(self.worker.call("POST", "/v1/questions/q/answer", {"answer": "approve"})[0], 404)
        self.assertEqual(self.worker.call("GET", "/v1/status")[0], 404)
        self.assertEqual(self.operator.call("POST", "/v1/machines/machine-a/join", {"boot_id": "b"})[0], 404)
        self.assertEqual(self.operator.call("GET", "/v1/status")[0], 200)

    def test_web_pages_and_unknown_hosts_are_refused(self) -> None:
        self.assertEqual(self.open("operator").call("GET", "/v1/status", Origin="http://127.0.0.1")[0], 403)
        self.assertEqual(self.open("operator").call("GET", "/v1/status", Host="evil.example")[0], 403)
        self.assertEqual(self.open("operator").call("GET", "/v1/status", Host="localhost:7410")[0], 200)

    def test_health_needs_no_secret_and_tells_nothing_else(self) -> None:
        caller = self.open("operator")
        caller.headers = {}
        self.assertEqual(caller.call("GET", "/health"), (200, {"status": "ok"}))

    def test_bad_bodies_are_refused_and_the_connection_goes_on(self) -> None:
        for body in (b"{", b"[]", b"[" * 100_000):
            self.assertEqual(self.open("operator").call("POST", "/v1/requests", body)[0], 400)
        self.assertEqual(self.operator.call("POST", "/v1/requests", {"project": "web-shop"})[0], 400)
        self.assertEqual(self.operator.call("GET", "/v1/requests")[0], 200)

    def test_large_body_is_refused_before_it_is_read(self) -> None:
        caller = self.open("operator")
        caller.connection.putrequest("POST", "/v1/requests")
        caller.connection.putheader("Authorization", "Bearer secret-of-the-operator")
        caller.connection.putheader("Content-Length", str(5 * 1024 * 1024))
        caller.connection.endheaders()
        self.assertEqual(caller.connection.getresponse().status, 413)

    def test_evidence_is_stored_once_under_its_own_hash(self) -> None:
        sha256 = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
        self.assertEqual(self.open("worker").call("PUT", f"/v1/evidence/{sha256}", b"test")[0], 201)
        self.assertEqual(self.open("worker").call("PUT", f"/v1/evidence/{sha256}", b"test")[0], 200)
        self.assertEqual(self.open("worker").call("PUT", f"/v1/evidence/{'0' * 64}", b"test")[0], 400)
        self.assertEqual(self.open("worker").call("PUT", "/v1/evidence/..%2Fstate.db", b"test")[0], 400)
        names = [path.name for path in (self.folder / "home" / "evidence").iterdir()]
        self.assertEqual(names, [sha256])

    def test_a_person_gets_the_evidence_as_it_was_stored(self) -> None:
        content = bytes(range(256))
        path = f"/v1/evidence/{hashlib.sha256(content).hexdigest()}"
        self.assertEqual(self.operator.call("GET", path)[0], 404)
        self.open("worker").call("PUT", path, content)
        connection = self.open("operator").connection
        connection.request("GET", path, headers={"Authorization": "Bearer secret-of-the-operator"})
        self.assertEqual(connection.getresponse().read(), content)
        self.assertEqual(self.open("operator").call("GET", "/v1/evidence/..%2Fstate.db")[0], 400)

    def test_the_clients_of_both_sides_carry_an_attachment(self) -> None:
        content = bytes(range(256))
        sha256 = hashlib.sha256(content).hexdigest()
        operator = Client("127.0.0.1", self.coordinator.port, "secret-of-the-operator")
        operator.put("attachments", sha256, content=content)
        address = Address.parse(f"http://127.0.0.1:{self.coordinator.port}")
        worker = Connection(address, "secret-of-the-worker", "machine-a")
        self.addCleanup(worker.close)
        self.assertEqual(worker.get_attachment(sha256), content)
        with self.assertRaises(RefusedError):
            worker.get_attachment("0" * 64)

    def test_a_worker_fetches_the_evidence_of_another_machine(self) -> None:
        content = bytes(range(256))
        sha256 = hashlib.sha256(content).hexdigest()
        worker = Connection(
            Address.parse(f"http://127.0.0.1:{self.coordinator.port}"), "secret-of-the-worker", "m"
        )
        self.addCleanup(worker.close)
        with self.assertRaises(RefusedError):
            worker.get_evidence(sha256)
        self.open("worker").call("PUT", f"/v1/evidence/{sha256}", content)
        self.assertEqual(worker.get_evidence(sha256), content)

    def test_waiting_claim_receives_a_job_as_soon_as_it_is_decided(self) -> None:
        worker_session = self.join()
        answers: list[Any] = []
        body = {"worker_session": worker_session, "free": {}, "wait_s": 10}
        claim = threading.Thread(
            target=lambda: answers.append(self.worker.call("POST", "/v1/machines/machine-a/claim", body))
        )
        claim.start()
        started = time.monotonic()
        self.assertEqual(self.operator.call("POST", "/v1/requests", REQUEST)[0], 201)
        claim.join()
        self.assertLess(time.monotonic() - started, 5)
        job = answers[0][1]["jobs"][0]
        self.assertEqual(job["spec"]["subject"], "request/cart")
        result = make_result(job, commit=commit(1), output={"status": "delivered"})
        sync = {
            "worker_session": worker_session,
            "measured": {},
            "holding": [job["token"]],
            "results": [result],
        }
        self.assertEqual(
            self.worker.call("POST", "/v1/machines/machine-a/sync", sync)[1]["accepted"], [job["key"]]
        )

    def test_waiting_claim_ends_when_a_finished_job_made_room(self) -> None:
        worker_session = self.join()
        path, body = (
            "/v1/machines/machine-a/claim",
            {"worker_session": worker_session, "free": {}, "wait_s": 10},
        )
        self.operator.call("POST", "/v1/requests", REQUEST)
        job = self.worker.call("POST", path, body)[1]["jobs"][0]
        self.operator.call("POST", "/v1/requests", {**REQUEST, "request_id": "other"})
        answers: list[Any] = []
        full = {**body, "free": {"agent": 0}}
        claim = threading.Thread(target=lambda: answers.append(self.open("worker").call("POST", path, full)))
        claim.start()
        claim.join(0.3)
        self.assertEqual(answers, [])
        started = time.monotonic()
        result = make_result(job, "exit")
        sync = {
            "worker_session": worker_session,
            "measured": {},
            "holding": [job["token"]],
            "results": [result],
        }
        self.worker.call("POST", "/v1/machines/machine-a/sync", sync)
        claim.join()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(answers[0][1]["jobs"], [])
        self.assertEqual(
            self.worker.call("POST", path, body)[1]["jobs"][0]["spec"]["subject"], "request/other"
        )

    def test_repeated_request_id_makes_one_request(self) -> None:
        self.assertEqual(self.operator.call("POST", "/v1/requests", REQUEST)[0], 201)
        self.assertEqual(self.operator.call("POST", "/v1/requests", REQUEST)[0], 200)
        self.assertEqual(len(self.operator.call("GET", "/v1/requests")[1]["items"]), 1)

    def test_events_wait_for_the_next_decision(self) -> None:
        last = self.operator.call("GET", "/v1/events?after=0&wait_s=0")[1]["next"]
        self.operator.call("POST", "/v1/requests", REQUEST)
        subjects: set[str] = set()
        while "request/cart" not in subjects:
            found = self.operator.call("GET", f"/v1/events?after={last}&wait_s=10")[1]
            self.assertGreater(found["next"], last)
            last = found["next"]
            subjects |= {item["subject"] for item in found["items"]}

    def test_second_coordinator_is_refused_at_once(self) -> None:
        with self.assertRaisesRegex(StateError, "already runs"):
            Coordinator(make_configuration(self.folder), self.folder / "home").__enter__()

    def test_no_secret_reaches_the_tables(self) -> None:
        self.join()
        self.operator.call("POST", "/v1/requests", REQUEST)
        content = b"".join(path.read_bytes() for path in (self.folder / "home").glob("state.db*"))
        self.assertNotIn(b"secret-of-the", content)

    def test_full_disk_grants_nothing_and_recovers(self) -> None:
        worker_session = self.join()
        body = {"worker_session": worker_session, "measured": {}}
        writer = self.coordinator.runtime.store.database.writer
        pages = writer.execute("PRAGMA page_count").fetchone()[0]
        text = "x" * 400_000
        self.coordinator.runtime.store.change(
            lambda change: change.connection.execute(f"PRAGMA max_page_count = {pages + 2}").fetchone()
        )
        status, answer = self.operator.call("POST", "/v1/requests", {**REQUEST, "text": text})
        self.assertEqual((status, answer["error"]["code"]), (503, "storage"))
        self.coordinator.runtime.store.change(
            lambda change: change.connection.execute("PRAGMA max_page_count = 1000000").fetchone()
        )
        self.assertEqual(self.operator.call("POST", "/v1/requests", {**REQUEST, "text": text})[0], 201)
        self.assertEqual(self.worker.call("POST", "/v1/machines/machine-a/sync", body)[0], 200)


class ServeTest(WorldTest):
    def test_serve_ends_when_asked_and_leaves_a_clean_database(self) -> None:
        stop = threading.Event()
        stop.set()
        loaded = Loaded(make_configuration(self.folder))
        with mock.patch("astronous.coordinator.service.Coordinator", wraps=Coordinator) as started:
            serve(loaded, self.folder / "home", stop)
            serve(loaded, self.folder / "home", stop)
        self.assertEqual(started.call_count, 2)

    def test_one_secret_for_both_roles_is_refused(self) -> None:
        configuration = make_configuration(self.folder)
        (self.folder / "worker").write_text("secret-of-the-operator", encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "same secret"):
            serve(Loaded(configuration), self.folder / "home", threading.Event())


if __name__ == "__main__":
    unittest.main()

"""A small factory for the panel's tests: the coordinator's interface over real HTTP, with its data as plain values."""

import http.client
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import parse_qsl, unquote, urlsplit

from astronous.interface.panel import Panel, PanelSettings
from astronous.interface.panel.coordinator import HttpCoordinator
from astronous.interface.panel.settings import parse_settings

SECRET = "secret-of-the-operator"
NOW = 1_000_000.0
COMMIT, NEWER_COMMIT = "a" * 40, "b" * 40
PICTURE = b"\x89PNG\r\n\x1a\n" + b"0" * 16
SHA256 = "c" * 64


def make_settings(**changes: Any) -> PanelSettings:
    return parse_settings({"listen": "127.0.0.1:0", "person": "owner", **changes}, "system-user")


def make_request(number: int, stage: str = "build", **changes: Any) -> dict[str, Any]:
    item = {
        "id": f"r-{number:05d}",
        "project": "web-shop",
        "title": f"Request {number}",
        "stage": stage,
        "priority": 0,
        "since": NOW - number,
        "reason": "plan.status is accepted",
    }
    return {**item, **changes}


def make_event(
    number: int, subject: str, action: str = "wait", reason: str = "run:gate is running"
) -> dict[str, Any]:
    return {
        "id": number,
        "at": NOW,
        "subject": subject,
        "action": action,
        "rule": "R1",
        "reason": reason,
        "facts": [f"{subject}/gate.result"],
        "outcome": "done",
    }


def make_question(basis: str = COMMIT) -> dict[str, Any]:
    return {
        "id": f"batch/b-1/ask_person:approve_batch/e4/{basis}/a1",
        "purpose": "approve_batch",
        "subject": "batch/b-1",
        "basis": basis,
        "text": "batch/b-1: 1 request(s): request/r-00001",
        "asked_at": NOW,
        "options": ["approve", "reject"],
        "evidence": [{"name": "wide.png", "variant": "wide", "sha256": SHA256, "media_type": "text/html"}],
    }


class FakeFactory:
    """Answers like the coordinator. A test changes the values and the panel has to notice."""

    def __init__(self) -> None:
        self.requests: dict[str, dict[str, Any]] = {}
        self.questions: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.reports: dict[str, Any] = {}
        self.files: dict[str, bytes] = {SHA256: PICTURE}
        self.details: dict[str, dict[str, Any]] = {}
        self.status: dict[str, Any] = {
            "now": NOW,
            "agents": {"used": 1, "limit": 40},
            "pools": [{"name": "factory", "used": 1, "limit": 40, "reason": ""}],
            "machines": [
                {"id": "machine-a", "state": "active", "seen_at": NOW, "reason": "", "free": {"cpu": 4}}
            ],
            "accounts": [
                {
                    "id": "account-a",
                    "state": "enabled",
                    "reason": "",
                    "paused_until": None,
                    "used_percent": 20.0,
                }
            ],
        }
        self.calls: list[tuple[str, str]] = []
        self.answers: list[dict[str, Any]] = []
        self.port = 0
        self._server: ThreadingHTTPServer | None = None

    def add(self, *items: dict[str, Any]) -> None:
        self.requests.update({item["id"]: item for item in items})

    def decide(self, subject: str, action: str = "wait", reason: str = "run:gate is running") -> None:
        self.events.append(make_event(len(self.events) + 1, subject, action, reason))

    def start(self) -> None:
        handler = type("Handler", (_Handler,), {"factory": self})
        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def answer(self, method: str, path: list[str], query: dict[str, str], body: Any) -> tuple[int, Any]:
        self.calls.append((method, "/".join(path)))
        match [method, *path]:
            case ["GET", "status"]:
                stages = [item["stage"] for item in list(self.requests.values())]
                totals = {stage: stages.count(stage) for stage in set(stages)}
                return 200, {**self.status, "requests": totals, "questions": len(self.questions)}
            case ["GET", "requests"]:
                names = sorted(name for name in list(self.requests) if name > query.get("after", ""))[:100]
                return 200, {
                    "items": [self.requests[name] for name in names],
                    "next": names[-1] if len(names) == 100 else None,
                }
            case ["GET", "requests", name] if name in self.requests:
                extra = {
                    "version": 1,
                    "commit": COMMIT,
                    "batch": "batch/b-1",
                    "round": 1,
                    "plan": {},
                    "history": [],
                    "jobs": [],
                    "evidence": [],
                }
                return 200, {**extra, **self.requests[name], **self.details.get(name, {})}
            case ["GET", "requests", name, "explain"] if name in self.requests:
                return 200, {"items": [item for item in self.events if item["subject"] == f"request/{name}"]}
            case ["GET", "questions"]:
                return 200, {"items": list(self.questions.values()), "next": None}
            case ["GET", "events"]:
                return 200, self._list_events(int(query["after"]), float(query["wait_s"]))
            case ["GET", "reports", name] if name in self.reports:
                return 200, self.reports[name]
            case ["GET", "evidence", name] if name in self.files:
                return 200, self.files[name]
            case ["POST", "questions", name, "answer"]:
                return self._record(name, body)
        return 404, {"error": {"code": "not_found", "message": "this does not exist", "fix": ""}}

    def _list_events(self, after: int, wait_s: float) -> dict[str, Any]:
        deadline = time.monotonic() + wait_s
        while len(self.events) <= after and time.monotonic() < deadline and self._server:
            time.sleep(0.01)
        items = self.events[after : after + 100]
        return {"items": items, "next": items[-1]["id"] if items else after}

    def _record(self, name: str, body: Any) -> tuple[int, Any]:
        question = self.questions.get(name)
        if not question or question["basis"] != body["basis"]:
            return 409, {
                "error": {
                    "code": "stale_question",
                    "message": "what this question is about has changed",
                    "fix": "Read the questions again",
                }
            }
        if body["by"] != "owner":
            return 403, {
                "error": {
                    "code": "not_allowed",
                    "message": f"{body['by']} may not answer",
                    "fix": "Ask one of owner",
                }
            }
        self.answers.append({"question": name, **body})
        del self.questions[name]
        return 200, {"id": name, "answer": body["answer"]}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    factory: FakeFactory

    def do_GET(self) -> None:  # noqa: N802
        self._answer()

    def do_POST(self) -> None:  # noqa: N802
        self._answer()

    def _answer(self) -> None:
        parts = urlsplit(self.path)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
        if self.headers.get("Authorization") != f"Bearer {SECRET}" or self.headers.get("Origin"):
            status, reply = (
                401,
                {"error": {"code": "unauthorized", "message": "the secret is wrong", "fix": ""}},
            )
        else:
            path = [unquote(part) for part in parts.path.removeprefix("/v1/").split("/")]
            status, reply = self.factory.answer(self.command, path, dict(parse_qsl(parts.query)), body)
        content = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: Any) -> None:
        return


class Browser:
    """Calls the panel the way the page does, and lets a test change any header."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.cookie = ""
        self.key = ""

    def call(
        self, method: str, path: str, body: Any = None, **headers: str | None
    ) -> tuple[int, dict[str, str], bytes]:
        own = f"127.0.0.1:{self.port}"
        sent: dict[str, str | None] = {"Host": own, "Cookie": self.cookie, "X-Panel-Key": self.key}
        if method == "POST":
            sent |= {"Origin": f"http://{own}", "Content-Type": "application/json"}
        sent |= {name.replace("_", "-"): value for name, value in headers.items()}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            content = body if isinstance(body, bytes) else None if body is None else json.dumps(body).encode()
            connection.request(
                method, path, content, {name: value for name, value in sent.items() if value is not None}
            )
            response = connection.getresponse()
            return (
                response.status,
                {name.lower(): value for name, value in response.getheaders()},
                response.read(),
            )
        finally:
            connection.close()

    def read(self, path: str) -> Any:
        status, _, content = self.call("GET", path)
        if status != 200:
            raise AssertionError(f"{path} answered {status}: {content[:300]!r}")
        return json.loads(content)

    def post(self, path: str, body: Any, **headers: str | None) -> tuple[int, Any]:
        status, _, content = self.call("POST", path, body, **headers)
        return status, json.loads(content)

    def enter(self, link: str) -> int:
        status, headers, content = self.call("POST", "/api/enter", {"token": link.partition("#enter=")[2]})
        if status == 200:
            self.cookie = headers["set-cookie"].partition(";")[0]
            self.key = json.loads(content)["key"]
        return status


class PanelTest(unittest.TestCase):
    """A panel over a fake factory. Nothing runs until a test opens it."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.now = NOW
        self.factory = FakeFactory()
        self.factory.start()
        self.addCleanup(self.factory.stop)
        quick = mock.patch.multiple("astronous.interface.panel.mirror", PAUSE_S=0.02, RETRY_S=0.05)
        quick.start()
        self.addCleanup(quick.stop)

    def connect(self) -> HttpCoordinator:
        return HttpCoordinator("127.0.0.1", self.factory.port, SECRET, timeout=10)

    def open_panel(self, settings: PanelSettings | None = None) -> Panel:
        panel = Panel(settings or make_settings(), self.connect(), self.home, lambda: self.now)
        panel.__enter__()
        self.addCleanup(panel.__exit__, None, None, None)
        self.wait_until(lambda: not panel.mirror.view.problem)
        return panel

    def open_browser(self, panel: Panel) -> Browser:
        browser = Browser(panel.port)
        self.assertEqual(browser.enter(panel.issue_link()), 200)
        return browser

    def wait_until(self, is_true: Any, seconds: float = 8.0) -> None:
        deadline = time.monotonic() + seconds
        while not is_true():
            if time.monotonic() > deadline:
                self.fail("it did not happen in time")
            time.sleep(0.01)

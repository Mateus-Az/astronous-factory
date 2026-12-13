"""What each address of the page's own interface does. Values in, values out; knows no sockets.

The browser never talks to the coordinator. Who answers is set on this computer, never by the page.
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from astronous.common.errors import AstronousError
from astronous.interface.panel.attention import describe_now, list_obstacles
from astronous.interface.panel.coordinator import Coordinator, RefusedError, UnreachableError
from astronous.interface.panel.index import Search
from astronous.interface.panel.mirror import Mirror, read_report
from astronous.interface.panel.sessions import Session, Sessions
from astronous.interface.panel.settings import PanelSettings

LONGEST_WAIT_S = 20.0
MAX_DECISIONS = 500
MAX_NOTE = 4000
_IMAGES = {
    b"\x89PNG\r\n\x1a\n": "image/png",
    b"\xff\xd8\xff": "image/jpeg",
    b"GIF8": "image/gif",
}


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: Mapping[str, str]
    body: Mapping[str, Any]
    session: Session


@dataclass(frozen=True)
class Response:
    status: int
    content: bytes
    media_type: str = "application/json; charset=utf-8"
    cookie: str | None = None
    """A new session cookie; empty text removes it."""
    headers: Mapping[str, str] = field(default_factory=dict)


def as_json(status: int, value: Any, cookie: str | None = None) -> Response:
    return Response(status, json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"), cookie=cookie)


def refuse(status: int, code: str, message: str, fix: str = "") -> Response:
    return as_json(status, {"error": {"code": code, "message": message, "fix": fix}})


class Routes:
    def __init__(
        self, coordinator: Coordinator, mirror: Mirror, sessions: Sessions, settings: PanelSettings
    ) -> None:
        self._coordinator = coordinator
        self._mirror = mirror
        self._sessions = sessions
        self._settings = settings
        self._operations: dict[tuple[str, str], Callable[[Request], Response]] = {
            ("GET", "/api/live"): self._wait,
            ("GET", "/api/now"): self._show_now,
            ("GET", "/api/requests"): self._list_requests,
            ("GET", "/api/request"): self._show_request,
            ("GET", "/api/capacity"): self._show_capacity,
            ("GET", "/api/quality"): self._show_quality,
            ("GET", "/api/cost"): self._show_cost,
            ("GET", "/api/evidence"): self._show_evidence,
            ("POST", "/api/answer"): self._answer,
            ("POST", "/api/leave"): self._leave,
        }

    def handle(self, request: Request) -> Response:
        try:
            return self._route(request)
        except RefusedError as error:
            return refuse(error.status, error.code, error.message, error.fix)
        except UnreachableError as error:
            return refuse(502, "unreachable", str(error))
        except AstronousError as error:
            return refuse(503, "unavailable", str(error))

    def _route(self, request: Request) -> Response:
        if (request.method, request.path) == ("POST", "/api/enter"):
            return self._enter(request)
        if not self._sessions.accepts(request.session):
            return refuse(401, "no_session", "this page is not logged in", "Open a new link from the command")
        operation = self._operations.get((request.method, request.path))
        if operation is None:
            return refuse(404, "not_found", "this address does not exist")
        return operation(request)

    def _enter(self, request: Request) -> Response:
        session = self._sessions.enter(str(request.body.get("token") or ""))
        if session is None:
            return refuse(
                401,
                "link_used",
                "this link was already used or is older than five minutes",
                "Ask for a new one",
            )
        return as_json(200, {"key": session.key}, cookie=session.cookie)

    def _leave(self, request: Request) -> Response:
        self._sessions.leave(request.session)
        return as_json(200, {}, cookie="")

    def _wait(self, request: Request) -> Response:
        wait_s = min(_read_number(request.query, "wait_s", 0), LONGEST_WAIT_S)
        view = self._mirror.wait_for_change(request.query.get("seen", ""), wait_s)
        return as_json(
            200,
            {
                "revision": view.revision,
                "problem": view.problem,
                "checked_at": view.checked_at,
                "person": self._settings.person,
                "waiting": len(view.questions),
                "stages": list(self._settings.path),
                "person_stages": sorted(self._settings.waits_for_person),
            },
        )

    def _show_now(self, request: Request) -> Response:
        view = self._mirror.view
        shown = describe_now(view.status, view.questions, view.index, self._mirror.activity, self._settings)
        return as_json(200, shown)

    def _list_requests(self, request: Request) -> Response:
        index, query = self._mirror.view.index, request.query
        search = Search(query.get("text", ""), query.get("project", ""), query.get("stage", ""))
        offset, limit = (
            int(_read_number(query, name, other)) for name, other in (("offset", 0), ("limit", 100))
        )
        found = index.find(search, offset, limit)
        return as_json(200, {**found, "stages": index.count_stages(), "projects": index.projects()})

    def _show_request(self, request: Request) -> Response:
        name = request.query.get("id", "")
        shown = self._coordinator.get("requests", name)
        decisions = self._coordinator.get("requests", name, "explain")["items"]
        subjects = {f"request/{name}", shown.get("batch")}
        questions = [item for item in self._mirror.view.questions if item.get("subject") in subjects]
        return as_json(
            200,
            {
                **shown,
                "decisions": decisions[: -MAX_DECISIONS - 1 : -1],
                "decisions_total": len(decisions),
                "questions": questions,
            },
        )

    def _show_capacity(self, request: Request) -> Response:
        status = self._mirror.view.status
        return as_json(
            200,
            {
                "now": status.get("now"),
                "agents": status.get("agents") or {},
                "pools": status.get("pools") or [],
                "machines": status.get("machines") or [],
                "accounts": status.get("accounts") or [],
                "obstacles": list_obstacles(status),
                "quota": read_report(self._coordinator, "quota"),
            },
        )

    def _show_quality(self, request: Request) -> Response:
        return self._report("quality")

    def _show_cost(self, request: Request) -> Response:
        return self._report("cost")

    def _report(self, name: str) -> Response:
        report = read_report(self._coordinator, name)
        return as_json(200, {"report": report, "activity": self._mirror.activity.summarize()})

    def _show_evidence(self, request: Request) -> Response:
        sha256 = request.query.get("sha256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", sha256):
            return refuse(400, "invalid", "`sha256` must be 64 hexadecimal digits")
        content = self._coordinator.read_evidence(sha256)
        # A file of an agent is named by its first bytes, never by what the agent says it is.
        return Response(200, content, _recognize(content), headers={"Content-Disposition": "attachment"})

    def _answer(self, request: Request) -> Response:
        given = {name: request.body.get(name, "") for name in ("question", "answer", "basis", "note")}
        if not all(isinstance(value, str) for value in given.values()) or not given["question"]:
            return refuse(400, "invalid", "`question`, `answer`, `basis` and `note` must be text")
        if len(given["note"]) > MAX_NOTE:
            return refuse(400, "invalid", f"a note has up to {MAX_NOTE} characters")
        question = given.pop("question")
        sent = self._coordinator.post(
            "questions", question, "answer", body={**given, "by": self._settings.person}
        )
        self._mirror.forget_question(question)
        return as_json(200, sent)


def _recognize(content: bytes) -> str:
    for start, media_type in _IMAGES.items():
        if content.startswith(start):
            return media_type
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return "application/octet-stream"
    return "text/plain; charset=utf-8"


def _read_number(query: Mapping[str, str], name: str, default: float) -> float:
    text = query.get(name, "")
    return float(text) if text.isascii() and text.isdigit() and len(text) < 12 else default

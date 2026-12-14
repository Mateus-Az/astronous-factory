"""A small GitHub on 127.0.0.1 and real Git repositories in a temporary folder, for the tests of the host module."""

import json
import re
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from astronous.delivery.host import Connector, FolderFactory, build_connector, parse_settings

TOKEN = "invented-token-value"
REPOSITORY = "/repos/example/web-shop"
LOGIN = "factory-bot"
START = 1_800_000_000.0


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


class FakeGitHub:
    """Keeps issues, pull requests, comments and statuses; every change takes one second of its own clock."""

    def __init__(self) -> None:
        self.seconds = 0
        self.issues: dict[int, dict[str, Any]] = {}
        self.comments: dict[int, dict[str, Any]] = {}
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.statuses: dict[str, list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, str]] = []
        self.tokens: set[str] = set()
        self.answers: list[tuple[int, dict[str, str], Any]] = []
        self.after_write = lambda: None
        self.before_page = lambda: None
        handler = type("Handler", (_Handler,), {"world": self})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def tick(self) -> str:
        self.seconds += 1
        return f"2027-03-01T{self.seconds // 3600:02}:{self.seconds // 60 % 60:02}:{self.seconds % 60:02}Z"

    def add_issue(
        self, title: str = "Add a cart", body: str = "Please", labels: tuple[str, ...] = ("astronous",)
    ) -> int:
        number = len(self.issues) + 1
        self.issues[number] = {
            "id": 1000 + number,
            "number": number,
            "title": title,
            "body": body,
            "user": {"login": "customer", "type": "User"},
            "labels": [{"name": label} for label in labels],
            "state": "open",
            "updated_at": self.tick(),
            "comments": 0,
        }
        return number

    def change(self, number: int, **fields: Any) -> None:
        self.issues[number].update(fields, updated_at=self.tick())

    def say(self, number: int, text: str, login: str = "customer", kind: str = "User") -> int:
        at, key = self.tick(), len(self.comments) + 1
        self.comments[key] = {
            "id": key,
            "issue_url": f"{self.url}{REPOSITORY}/issues/{number}",
            "body": text,
            "user": {"login": login, "type": kind},
            "created_at": at,
            "updated_at": at,
        }
        self.issues[number]["comments"] += 1
        self.issues[number]["updated_at"] = at
        return key

    def review(self, number: int, state: str, commit: str, login: str = "Lead-Login", text: str = "") -> None:
        at = self.tick()
        item = {"id": at_number(at), "state": state, "commit_id": commit, "body": text, "submitted_at": at}
        self.reviews.setdefault(number, []).append({**item, "user": {"login": login, "type": "User"}})
        self.issues[number]["updated_at"] = at

    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] != "GET"]

    def pulls(self) -> list[dict[str, Any]]:
        return [item for item in self.issues.values() if "pull_request" in item]

    def answer(self, method: str, path: str, query: dict[str, str], body: dict[str, Any]) -> tuple[int, Any]:
        rest = path.removeprefix(REPOSITORY)
        if path == "/user":
            return 200, {"login": LOGIN}
        if method == "GET":
            return self._read(rest, query)
        self.after = True
        return self._write(method, rest, body)

    def _read(self, rest: str, query: dict[str, str]) -> tuple[int, Any]:
        if rest == "":
            return 200, {"full_name": "example/web-shop"}
        if rest == "/issues":
            return 200, self._chosen(query)
        if rest == "/issues/comments":
            found = [item for item in self.comments.values() if item["updated_at"] >= query.get("since", "")]
            return 200, sorted(found, key=lambda item: item["updated_at"])
        if match := re.fullmatch(r"/issues/(\d+)/comments", rest):
            return 200, [
                item for item in self.comments.values() if item["issue_url"].endswith(f"/{match[1]}")
            ]
        if rest == "/pulls":
            branch = query["head"].split(":")[1]
            return 200, [item for item in self.pulls() if item["head"]["ref"] == branch]
        if match := re.fullmatch(r"/pulls/(\d+)", rest):
            return 200, self.issues[int(match[1])]
        if match := re.fullmatch(r"/pulls/(\d+)/(reviews|comments)", rest):
            return 200, self.reviews.get(int(match[1]), []) if match[2] == "reviews" else []
        if match := re.fullmatch(r"/commits/(\w+)/status", rest):
            return 200, {"statuses": self.statuses.get(match[1], [])[-1:]}
        return 404, {"message": "Not Found"}

    def _chosen(self, query: dict[str, str]) -> list[dict[str, Any]]:
        found = [item for item in self.issues.values() if item["updated_at"] >= query.get("since", "")]
        if query["state"] == "open":
            found = [item for item in found if item["state"] == "open"]
        if "labels" in query:
            found = [item for item in found if query["labels"] in [label["name"] for label in item["labels"]]]
        return sorted(found, key=lambda item: item["updated_at"])

    def _write(self, method: str, rest: str, body: dict[str, Any]) -> tuple[int, Any]:
        if rest == "/pulls":
            if any(item["head"]["ref"] == body["head"] and item["state"] == "open" for item in self.pulls()):
                return 422, {"message": "A pull request already exists"}
            number = self.add_issue(body["title"], body["body"], ())
            self.issues[number] |= {
                "pull_request": {},
                "draft": body["draft"],
                "head": {"ref": body["head"], "sha": "0" * 40},
                "html_url": f"https://code.example/pull/{number}",
                "user": {"login": LOGIN, "type": "User"},
            }
            return 201, self.issues[number]
        if match := re.fullmatch(r"/pulls/(\d+)", rest):
            self.change(int(match[1]), **body)
            return 200, self.issues[int(match[1])]
        if match := re.fullmatch(r"/issues/(\d+)/comments", rest):
            return 201, self.comments[self.say(int(match[1]), body["body"], LOGIN)]
        if match := re.fullmatch(r"/issues/comments/(\d+)", rest):
            if int(match[1]) not in self.comments:
                return 404, {"message": "Not Found"}
            self.comments[int(match[1])].update(body, updated_at=self.tick())
            return 200, self.comments[int(match[1])]
        if match := re.fullmatch(r"/statuses/(\w+)", rest):
            self.statuses.setdefault(match[1], []).append(body)
            return 201, body
        return 404, {"message": "Not Found"}


def at_number(at: str) -> int:
    return int(re.sub(r"\D", "", at))


class _Handler(BaseHTTPRequestHandler):
    world: FakeGitHub
    protocol_version = "HTTP/1.1"

    def _serve(self) -> None:
        world = self.world
        address = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(address.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else {}
        world.calls.append((self.command, address.path.removeprefix(REPOSITORY)))
        world.tokens.add(self.headers.get("Authorization", ""))
        if world.answers:
            self._reply(*world.answers.pop(0))
            return
        status, data = world.answer(self.command, address.path, query, body)
        headers = {}
        if isinstance(data, list):
            data, headers = self._page(address.path, query, data)
        tag = f'"{hash(json.dumps(data, sort_keys=True))}"'
        if self.command == "GET" and self.headers.get("If-None-Match") == tag:
            self._reply(304, {"ETag": tag}, None)
            return
        self._reply(status, {**headers, "ETag": tag}, data)
        world.before_page()
        if self.command != "GET":
            world.after_write()

    do_GET = do_POST = do_PATCH = _serve  # noqa: N815

    def _page(self, path: str, query: dict[str, str], data: list[Any]) -> tuple[list[Any], dict[str, str]]:
        size, page = int(query.get("per_page", 30)), int(query.get("page", 1))
        headers = {}
        if len(data) > page * size:
            following = urlencode({**query, "page": page + 1})
            headers["Link"] = f'<{self.world.url}{path}?{following}>; rel="next"'
        return data[(page - 1) * size : page * size], headers

    def _reply(self, status: int, headers: dict[str, str], data: Any) -> None:
        content = b"" if data is None else data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        for name, value in {"Date": "Mon, 01 Mar 2027 00:01:00 GMT", **headers}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def send_response(self, code: int, message: str | None = None) -> None:
        self.send_response_only(code, message)

    def log_message(self, *_: object) -> None:
        return


def git(folder: Path, *arguments: str) -> str:
    identity = [
        "-c",
        "user.name=builder",
        "-c",
        "user.email=builder@example.com",
        "-c",
        "commit.gpgsign=false",
    ]
    done = subprocess.run(
        ["git", "-C", str(folder), *identity, *arguments],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout.strip()


class HostCase(unittest.TestCase):
    """A remote repository with one commit on `main`, and a clone with more work."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.remote = self.root / "remote.git"
        self.clone = self.root / "clone"
        git(self.root, "init", "--quiet", "--bare", "--initial-branch=main", str(self.remote))
        git(self.root, "init", "--quiet", "--initial-branch=main", str(self.clone))
        self.commit("start")
        git(self.clone, "push", "--quiet", str(self.remote), "main")
        self.clock = Clock()
        self.factory = FolderFactory(self.root / "state")

    def commit(self, text: str) -> str:
        (self.clone / "work.txt").write_text(text, encoding="utf-8")
        git(self.clone, "add", "work.txt")
        git(self.clone, "commit", "--quiet", "--message", text)
        return git(self.clone, "rev-parse", "HEAD")

    def tips(self) -> dict[str, str]:
        rows = (line.split("\t") for line in git(self.root, "ls-remote", str(self.remote)).splitlines())
        return {name: commit for commit, name in rows}

    def entry(self, **changes: Any) -> dict[str, Any]:
        base = {"host": "git", "remote": str(self.remote), "clone": str(self.clone), "send": True}
        return {**base, **changes}

    def connect(self, **changes: Any) -> Connector:
        settings = parse_settings("web-shop", self.entry(**changes), self.root)
        environ = {"CODE_TOKEN": TOKEN}
        return build_connector(settings, self.factory, self.root / "state", environ, self.clock)

    def kinds(self) -> list[str]:
        return [event["kind"] for event in self.factory.events()]


class GitHubCase(HostCase):
    def setUp(self) -> None:
        super().setUp()
        self.world = FakeGitHub()
        self.addCleanup(self.world.close)

    def entry(self, **changes: Any) -> dict[str, Any]:
        github = {
            "host": "github",
            "repository": "example/web-shop",
            "api": self.world.url,
            "token": {"environment": "CODE_TOKEN"},
            "people": {"lead-login": "owner"},
        }
        return super().entry(**{**github, **changes})


if __name__ == "__main__":
    unittest.main()

"""Speaks HTTP to browsers: which names and pages may call, the fixed files, and the limits. Knows no factory."""

import json
import logging
import socket
from collections.abc import Callable
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from astronous.config.platform import ALLOW_REUSE_ADDRESS
from astronous.interface.panel.routes import Request, Response, refuse
from astronous.interface.panel.sessions import Session

_log = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
MAX_CONNECTIONS = 128
IDLE_CONNECTION_S = 60.0
KEY_HEADER = "X-Panel-Key"
WEB = Path(__file__).with_name("web")
_MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@dataclass(frozen=True)
class Door:
    names: frozenset[str]
    """Accepted `Host` names without the port; the port must be the one in use, unless the name was configured."""
    configured: frozenset[str]
    session_s: float


def load_files(folder: Path = WEB) -> dict[str, Response]:
    """Read the page once. Only these addresses exist, so no request can name a path on the disk."""
    files = {
        f"/{path.name}": Response(200, path.read_bytes(), _MEDIA_TYPES[path.suffix])
        for path in sorted(folder.iterdir())
        if path.suffix in _MEDIA_TYPES
    }
    return {"/": files["/index.html"], **files}


class Server(ThreadingHTTPServer):
    allow_reuse_address = ALLOW_REUSE_ADDRESS
    daemon_threads = True
    block_on_close = False
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], handle: Callable[[Request], Response], door: Door) -> None:
        self.handle = handle
        self.door = door
        self.files = load_files()
        self._places = BoundedSemaphore(MAX_CONNECTIONS)
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        super().__init__(address, _Handler)

    @property
    def cookie_name(self) -> str:
        # Cookies ignore the port, so two panels on one computer need two names.
        return f"astronous_panel_{self.server_address[1]}"

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._places.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._places.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        _log.debug("a connection ended early", exc_info=True)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    timeout = IDLE_CONNECTION_S
    server: Server

    def do_GET(self) -> None:  # noqa: N802
        self._answer()

    def do_POST(self) -> None:  # noqa: N802
        self._answer()

    def _answer(self) -> None:
        try:
            response = self._find_refusal() or self._route()
        except Exception:
            _log.exception("a request could not be handled")
            self.close_connection = True
            response = refuse(500, "internal", "the panel failed; its log says why")
        self._send(response)

    def _find_refusal(self) -> Response | None:
        """Refuse another site: a rebound name shows in `Host`, a foreign page in `Origin` or `Sec-Fetch-Site`."""
        host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
        if not self._is_own_host(host):
            return self._close(
                refuse(403, "host", "this name is not accepted", "Add it to `hosts` in panel.yaml")
            )
        is_foreign = origin is not None and urlsplit(origin).netloc.lower() != host.lower()
        is_page = self.command == "GET" and not self.path.startswith("/api/")
        came_from = self.headers.get("Sec-Fetch-Site", "same-origin")
        if is_foreign or (not is_page and came_from not in ("same-origin", "none")):
            return self._close(refuse(403, "origin", "another site may not call the panel"))
        if self.command == "POST" and (
            origin is None or self.headers.get_content_type() != "application/json"
        ):
            return self._close(refuse(403, "origin", "a change must come from the page itself, as JSON"))
        return None

    def _is_own_host(self, host: str) -> bool:
        name, _, port = host.lower().rpartition(":") if not host.endswith("]") else (host.lower(), "", "")
        name = (name or host.lower()).strip("[]")
        if name in self.server.door.configured:
            return True
        return name in self.server.door.names and port == str(self.server.server_address[1])

    def _route(self) -> Response:
        parts = urlsplit(self.path)
        if self.command == "GET" and parts.path in self.server.files:
            return self.server.files[parts.path]
        if not parts.path.startswith("/api/"):
            return self._close(refuse(404, "not_found", "this address does not exist"))
        body = self._read_body()
        if body is None:
            return self._close(
                refuse(400, "invalid", f"the body must be a JSON object up to {MAX_BODY} bytes")
            )
        query = dict(parse_qsl(parts.query))
        return self.server.handle(Request(self.command, parts.path, query, body, self._read_session()))

    def _read_body(self) -> dict[str, Any] | None:
        if self.command == "GET":
            return {}
        length = self.headers.get("Content-Length", "")
        if not length.isascii() or not length.isdigit() or int(length) > MAX_BODY:
            return None
        try:
            body = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            return None
        return body if isinstance(body, dict) else None

    def _read_session(self) -> Session:
        try:
            found = SimpleCookie(self.headers.get("Cookie", "")).get(self.server.cookie_name)
        except CookieError:
            found = None
        return Session(found.value if found else "", self.headers.get(KEY_HEADER, ""))

    def _close(self, response: Response) -> Response:
        # What the caller still sends is not read, so the connection cannot be used again.
        self.close_connection = True
        return response

    def _send(self, response: Response) -> None:
        self.send_response(response.status)
        headers = {**SECURITY_HEADERS, "Cache-Control": "no-store", **response.headers}
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Type", response.media_type)
        self.send_header("Content-Length", str(len(response.content)))
        if response.cookie is not None:
            age = int(self.server.door.session_s) if response.cookie else 0
            self.send_header(
                "Set-Cookie",
                f"{self.server.cookie_name}={response.cookie}; Path=/api; Max-Age={age}; HttpOnly; SameSite=Strict",
            )
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(response.content)

    def version_string(self) -> str:
        return "astronous"

    def log_message(self, format: str, *args: Any) -> None:
        _log.debug("%s %s", self.address_string(), format % args)

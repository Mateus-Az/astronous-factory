"""Speaks HTTP on the configured address: who calls, how much they may send, and JSON in both directions.

What a route does is in `api`. Only two secrets exist, and they are compared without telling which part was wrong.
"""

import hmac
import json
import logging
import os
import shutil
import socket
import time
from collections.abc import Callable, Collection, Mapping
from contextlib import suppress
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from typing import Any, BinaryIO, cast
from urllib.parse import parse_qsl, urlsplit

from astronous.config.platform import ALLOW_REUSE_ADDRESS
from astronous.coordinator.api import Api, Call, Reply, Role, refuse
from astronous.coordinator.blobs import MAX_BYTES
from astronous.coordinator.errors import RefusalError, invalid

_log = logging.getLogger(__name__)
MAX_BODY = 4 * 1024 * 1024
MAX_CONNECTIONS = 512
IDLE_CONNECTION_S = 120.0
_LAST_BYTES_S = 1.0
"""How long a refused caller may go on sending before its connection is closed."""


@dataclass(frozen=True)
class Door:
    """Who may come in."""

    secrets: Mapping[Role, str]
    hosts: Collection[str]
    """Accepted `Host` names, without the port."""
    health: Callable[[], str]


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Closing must not wait for a worker that keeps its connection open.
    block_on_close = False
    request_queue_size = 128
    allow_reuse_address = ALLOW_REUSE_ADDRESS

    def __init__(self, address: tuple[str, int], api: Api, door: Door) -> None:
        self.api = api
        self.door = door
        self._places = BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, _Handler)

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
    # Without it every small answer waited 41 ms for the acknowledgement of the one before.
    disable_nagle_algorithm = True
    timeout = IDLE_CONNECTION_S
    server: Server

    def do_GET(self) -> None:  # noqa: N802
        self._answer()

    def do_POST(self) -> None:  # noqa: N802
        self._answer()

    def do_PUT(self) -> None:  # noqa: N802
        self._answer()

    def _answer(self) -> None:
        try:
            reply = self._route()
        except RefusalError as error:
            # What the caller still sends is not read, so the connection cannot be used again.
            self.close_connection = True
            self._send(refuse(error))
            self._read_away()
        else:
            self._send(reply)

    def _route(self) -> Reply:
        parts = urlsplit(self.path)
        path = parts.path
        self._require_direct_call()
        if path == "/health" and self.command == "GET":
            return Reply(200, {"status": self.server.door.health()})
        role = self._authenticate()
        size = self._read_size()
        query = dict(parse_qsl(parts.query))
        if self.server.api.is_upload(self.command, path):
            self._require_size(size, MAX_BYTES)
            # An upload that is refused half way leaves bytes behind.
            self.close_connection = True
            return self.server.api.handle(
                Call(self.command, path, role, query, {}, cast(BinaryIO, self.rfile), size)
            )
        self._require_size(size, MAX_BODY)
        return self.server.api.handle(Call(self.command, path, role, query, self._read_body(size)))

    def _read_away(self) -> None:
        """Take what the caller still sends: a connection closed on unread bytes can lose the answer on its way."""
        left = min(self._stated_size(), MAX_BODY)
        self.connection.settimeout(_LAST_BYTES_S)
        deadline = time.monotonic() + _LAST_BYTES_S
        with suppress(OSError):
            self.connection.shutdown(socket.SHUT_WR)
            while left > 0 and time.monotonic() < deadline and (chunk := self.rfile.read1(min(left, 65536))):
                left -= len(chunk)

    def _stated_size(self) -> int:
        text = self.headers.get("Content-Length", "0")
        return int(text) if text.isascii() and text.isdigit() else 0

    def _require_direct_call(self) -> None:
        """Refuse a web page: a browser adds `Origin`, and a rebound name shows in `Host`."""
        if self.headers.get("Origin") is not None:
            raise RefusalError(403, "origin", "a web page may not call the coordinator")
        host = self.headers.get("Host", "")
        name = host.rpartition(":")[0] if ":" in host and not host.endswith("]") else host
        if name.strip("[]").lower() not in self.server.door.hosts:
            raise RefusalError(403, "host", "this `Host` is not accepted", "Add it to `factory.hosts`")

    def _authenticate(self) -> Role:
        given = self.headers.get("Authorization", "").encode("latin-1", "replace")
        # Both are always compared, so the time of an answer does not tell which role a guess is close to.
        matches = [
            role
            for role, secret in self.server.door.secrets.items()
            if hmac.compare_digest(given, f"Bearer {secret}".encode())
        ]
        if not matches:
            raise RefusalError(401, "unauthorized", "the secret is missing or wrong")
        return matches[0]

    def _read_size(self) -> int:
        if self.headers.get("Transfer-Encoding"):
            raise RefusalError(411, "length", "send `Content-Length` instead of chunks")
        text = self.headers.get("Content-Length", "0")
        if not text.isascii() or not text.isdigit():
            raise invalid("`Content-Length` must be a number")
        return int(text)

    def _require_size(self, size: int, highest: int) -> None:
        if size > highest:
            raise RefusalError(413, "too_large", f"this route takes up to {highest} bytes")

    def _read_body(self, size: int) -> dict[str, Any]:
        if not size:
            return {}
        try:
            body = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError) as error:
            raise invalid(f"the body is not JSON: {error}") from error
        if not isinstance(body, dict):
            raise invalid("the body must be a JSON object")
        return body

    def _send(self, reply: Reply) -> None:
        if reply.file:
            with reply.file.open("rb") as content:
                self._send_head(reply.status, "application/octet-stream", os.fstat(content.fileno()).st_size)
                shutil.copyfileobj(content, self.wfile)
            return
        text = json.dumps(reply.body, ensure_ascii=False).encode()
        self._send_head(reply.status, "application/json; charset=utf-8", len(text))
        self.wfile.write(text)

    def _send_head(self, status: int, media_type: str, size: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(size))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()

    def version_string(self) -> str:
        return "astronous"

    def log_message(self, format: str, *args: Any) -> None:
        _log.debug("%s %s", self.address_string(), format % args)


def open_server(host: str, port: int, api: Api, door: Door) -> Server:
    """Bind the address. Port 0 takes any free one.

    Raises:
        OSError: The address is in use or does not exist.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    kind = type("AddressedServer", (Server,), {"address_family": family})
    server: Server = kind((host, port), api, door)
    return server

"""Listens for the host's webhook and uses it only as a doorbell: "read the host now".

The content of a call is checked and thrown away. What changed is always read from the host itself, so a forged,
repeated or lost call can never create an event.
"""

import hashlib
import hmac
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer

from astronous.config.platform import ALLOW_REUSE_ADDRESS
from astronous.delivery.host.secret import Secret
from astronous.delivery.host.settings import Webhook

MAX_BODY = 25 * 1024 * 1024
SECONDS_PER_CALL = 5.0


class _Server(HTTPServer):
    allow_reuse_address = ALLOW_REUSE_ADDRESS


class Doorbell:
    """Calls are answered one at a time: a slow caller can delay the bell, and polling goes on without it."""

    def __init__(self, settings: Webhook, secret: Secret, ring: Callable[[], None]) -> None:
        self._server = _Server((settings.address, settings.port), _handler(secret, ring))
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1})

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def __enter__(self) -> "Doorbell":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


def _handler(secret: Secret, ring: Callable[[], None]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = SECONDS_PER_CALL

        def do_POST(self) -> None:  # noqa: N802
            status = self._judge()
            if status == 204:
                ring()
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()

        def _judge(self) -> int:
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdigit():
                return 411
            if len(length) > 9 or int(length) > MAX_BODY:
                return 413
            expected = hmac.new(secret.reveal().encode(), digestmod=hashlib.sha256)
            deadline, missing = time.monotonic() + SECONDS_PER_CALL, int(length)
            while missing:
                chunk = self.rfile.read1(min(missing, 65536))
                if not chunk or time.monotonic() > deadline:
                    return 400
                expected.update(chunk)
                missing -= len(chunk)
            given = self.headers.get("X-Hub-Signature-256", "").encode("utf-8", "replace")
            return 204 if hmac.compare_digest(given, b"sha256=" + expected.hexdigest().encode()) else 401

        def log_message(self, *_: object) -> None:
            return

    return Handler

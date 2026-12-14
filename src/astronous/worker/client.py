"""Speaks to the coordinator over HTTP. Decides nothing: it says whether the request was accepted, refused or lost."""

import http.client
import json
import selectors
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from astronous.common.errors import AstronousError, ConfigError

REQUEST_TIMEOUT_S = 10.0
"""Well below the time between the end of a lease and the moment its work may start elsewhere."""
_UPLOAD_TIMEOUT_S = 120.0
_RETRIED = frozenset({429, 500, 502, 503, 504})
_Waiter: type[selectors.BaseSelector] = getattr(selectors, "PollSelector", selectors.SelectSelector)
"""Windows has no `poll`; its `select` takes a socket of any number, which the POSIX one does not."""


class UnreachableError(AstronousError):
    """No usable answer. The same request may be sent again: every one of them is safe to repeat."""


class RefusedError(AstronousError):
    """The coordinator understood the request and said no."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"the coordinator refused the request ({status} {code}): {message}")
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Address:
    scheme: str
    host: str
    port: int
    prefix: str

    @classmethod
    def parse(cls, url: str) -> "Address":
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError(f"the coordinator address must be like http://127.0.0.1:7410, not {url!r}")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return cls(parts.scheme, parts.hostname, port, parts.path.rstrip("/"))


class Connection:
    """One kept-alive connection. Each thread has its own, so a long wait never delays a heartbeat."""

    def __init__(self, address: Address, secret: str, machine: str) -> None:
        self._address = address
        self._secret = secret
        self._machine = quote(machine, safe="")
        self._http: http.client.HTTPConnection | None = None

    def join(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post("join", body, REQUEST_TIMEOUT_S)

    def claim(self, body: Mapping[str, Any], wait_s: float) -> list[dict[str, Any]]:
        """Wait up to `wait_s` for work that fits."""
        answer = self._post("claim", {**body, "wait_s": wait_s}, wait_s + REQUEST_TIMEOUT_S)
        return list(answer.get("jobs") or ())

    def sync(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post("sync", body, REQUEST_TIMEOUT_S)

    def put_evidence(self, sha256: str, path: Path) -> None:
        """Store one file. Storing it again is harmless."""
        with path.open("rb") as stream:
            headers = {"Content-Length": str(path.stat().st_size)}
            self._request("PUT", f"evidence/{sha256}", stream, headers, _UPLOAD_TIMEOUT_S)

    def get_attachment(self, sha256: str) -> bytes:
        status, payload = self._exchange("GET", f"attachments/{sha256}", None, {}, _UPLOAD_TIMEOUT_S)
        if status >= 300:
            _read_answer(status, payload)
        return payload

    def get_evidence(self, sha256: str) -> bytes:
        status, payload = self._exchange("GET", f"evidence/{sha256}", None, {}, _UPLOAD_TIMEOUT_S)
        if status >= 300:
            _read_answer(status, payload)
        return payload

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    def _post(self, action: str, body: Mapping[str, Any], timeout_s: float) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        route = f"machines/{self._machine}/{action}"
        return self._request("POST", route, json.dumps(body).encode(), headers, timeout_s)

    def _request(
        self, method: str, route: str, body: Any, headers: Mapping[str, str], timeout_s: float
    ) -> dict[str, Any]:
        return _read_answer(*self._exchange(method, route, body, headers, timeout_s))

    def _exchange(
        self, method: str, route: str, body: Any, headers: Mapping[str, str], timeout_s: float
    ) -> tuple[int, bytes]:
        connection = self._open(timeout_s)
        sent = {"Authorization": f"Bearer {self._secret}", **headers}
        try:
            connection.request(method, f"{self._address.prefix}/v1/{route}", body, sent)
            response = connection.getresponse()
            payload = response.read()
        except (OSError, http.client.HTTPException) as error:
            self.close()
            raise UnreachableError(f"no answer from the coordinator to {route}: {error!r}") from error
        return response.status, payload

    def _open(self, timeout_s: float) -> http.client.HTTPConnection:
        if self._http is not None and self._http.sock is not None and _has_input(self._http.sock):
            # Nothing is owed on an idle connection, so input means that the other side closed it.
            self.close()
        if self._http is None:
            secure = self._address.scheme == "https"
            kind = http.client.HTTPSConnection if secure else http.client.HTTPConnection
            self._http = kind(self._address.host, self._address.port, timeout=timeout_s)
        if self._http.sock is not None:
            self._http.sock.settimeout(timeout_s)
        self._http.timeout = timeout_s
        return self._http


def _has_input(connection: socket.socket) -> bool:
    with _Waiter() as waiter:
        waiter.register(connection, selectors.EVENT_READ)
        return bool(waiter.select(0))


def _read_answer(status: int, payload: bytes) -> dict[str, Any]:
    try:
        answer = json.loads(payload) if payload.strip() else {}
    except ValueError:
        answer = None
    if status in _RETRIED or not isinstance(answer, dict):
        raise UnreachableError(f"the coordinator cannot answer now (status {status})")
    if status >= 300:
        error = answer.get("error")
        details = error if isinstance(error, dict) else {}
        message = " ".join(str(details.get(name) or "") for name in ("message", "fix")).strip()
        raise RefusedError(status, str(details.get("code") or ""), message)
    return answer

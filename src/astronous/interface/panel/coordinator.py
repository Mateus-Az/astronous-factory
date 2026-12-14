"""The panel's side of the coordinator's HTTP interface. Holds the operator secret; nothing above it sees it."""

import http.client
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote, urlencode

from astronous.common.errors import AstronousError

JsonObject = dict[str, Any]
MAX_ANSWER = 64 * 1024 * 1024
MAX_EVIDENCE = 16 * 1024 * 1024


class UnreachableError(AstronousError):
    """No usable answer came. A change that was sent may or may not have happened."""


class RefusedError(AstronousError):
    """The coordinator answered no, with the reason it gave."""

    def __init__(self, status: int, code: str, message: str, fix: str = "") -> None:
        super().__init__(f"{message}. {fix}" if fix else message)
        self.status = status
        self.code = code
        self.message = message
        self.fix = fix


class Coordinator(Protocol):
    """What the panel needs from the running factory."""

    def get(self, *path: str, **query: str | float) -> JsonObject: ...

    def post(self, *path: str, body: Mapping[str, Any]) -> JsonObject: ...

    def read_evidence(self, sha256: str) -> bytes: ...


@dataclass(frozen=True)
class HttpCoordinator:
    host: str
    port: int
    secret: str = field(repr=False)
    timeout: float = 30.0

    def get(self, *path: str, **query: str | float) -> JsonObject:
        status, content = self._send("GET", _address(path) + (f"?{urlencode(query)}" if query else ""), None)
        return _interpret(status, content)

    def post(self, *path: str, body: Mapping[str, Any]) -> JsonObject:
        return _interpret(*self._send("POST", _address(path), json.dumps(body).encode()))

    def read_evidence(self, sha256: str) -> bytes:
        status, content = self._send("GET", _address(("evidence", sha256)), None, MAX_EVIDENCE)
        if status != 200:
            _interpret(status, content)
            raise UnreachableError(f"the coordinator answered {status} instead of the evidence")
        return content

    def _send(
        self, method: str, address: str, body: bytes | None, most: int = MAX_ANSWER
    ) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        headers = {"Authorization": f"Bearer {self.secret}", "Content-Type": "application/json"}
        try:
            connection.request(method, address, body, headers)
            response = connection.getresponse()
            content = response.read(most + 1)
        except (OSError, http.client.HTTPException) as error:
            raise UnreachableError(
                f"no answer from the coordinator at {self.host}:{self.port}; is `astronous start` running?"
            ) from error
        finally:
            connection.close()
        if len(content) > most:
            raise UnreachableError(f"the answer is larger than {most} bytes")
        return response.status, content


def _address(path: tuple[str, ...]) -> str:
    return "/v1/" + "/".join(quote(part, safe="") for part in path)


def _interpret(status: int, content: bytes) -> JsonObject:
    try:
        answer = json.loads(content)
    except (ValueError, RecursionError) as error:
        raise UnreachableError(
            f"the answer ({status}) is not JSON; is another program on the coordinator's port?"
        ) from error
    if not isinstance(answer, dict):
        raise UnreachableError(f"the answer ({status}) is not a JSON object")
    if status < 400:
        return answer
    refusal = answer.get("error")
    details: Mapping[str, Any] = refusal if isinstance(refusal, dict) else {}
    raise RefusedError(
        status,
        str(details.get("code") or "refused"),
        str(details.get("message") or f"the coordinator answered {status}"),
        str(details.get("fix") or ""),
    )

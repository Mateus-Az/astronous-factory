"""The operator's side of the coordinator's HTTP interface. Sends and receives JSON; knows no command."""

import http.client
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from astronous.common.errors import AstronousError, ConfigError
from astronous.common.files import decode_written
from astronous.config.model import Factory
from astronous.config.sections import calling_address

JsonObject = dict[str, Any]


class CoordinatorError(AstronousError):
    """The coordinator could not be reached, or refused what was asked."""


@dataclass(frozen=True)
class Client:
    host: str
    port: int
    secret: str
    timeout: float = 30.0

    def get(self, *path: str, **query: str | int | None) -> JsonObject:
        given = {key: value for key, value in query.items() if value is not None}
        return self._send("GET", _address(path) + (f"?{urlencode(given)}" if given else ""), None)

    def post(self, *path: str, body: Mapping[str, Any]) -> JsonObject:
        """Send a change. A lost reply leaves open whether it happened; every route accepts the same body again."""
        return self._send("POST", _address(path), json.dumps(body).encode())

    def put(self, *path: str, content: bytes) -> JsonObject:
        """Send the content of a file. Sending it again is harmless."""
        return self._send("PUT", _address(path), content)

    def _send(self, method: str, address: str, body: bytes | None) -> JsonObject:
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        headers = {"Authorization": f"Bearer {self.secret}", "Content-Type": "application/json"}
        try:
            connection.request(method, address, body, headers)
            response = connection.getresponse()
            content = response.read()
        except (OSError, http.client.HTTPException) as error:
            raise CoordinatorError(
                f"no answer from {self.host}:{self.port} ({error}); is `astronous start` running?"
            ) from error
        finally:
            connection.close()
        return _interpret(response.status, content)


def connect(factory: Factory) -> Client:
    """Prepare a client with the operator's secret.

    Raises:
        ConfigError: The secret cannot be read, or cannot travel in a header.
    """
    return Client(calling_address(factory.host), factory.port, read_secret(factory.operator_secret))


def read_secret(path: Path) -> str:
    try:
        secret = decode_written(path.read_bytes()).strip()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"the secret in {path} cannot be read: {error}") from error
    if not secret or not secret.isascii() or not secret.isprintable():
        raise ConfigError(
            f"{path} must hold one line of text; `astronous init` writes a new one if you delete it"
        )
    return secret


def _address(path: tuple[str, ...]) -> str:
    return "/v1/" + "/".join(quote(part, safe="") for part in path)


def _interpret(status: int, content: bytes) -> JsonObject:
    try:
        answer = json.loads(content)
    except ValueError as error:
        raise CoordinatorError(
            f"the answer ({status}) is not JSON; is another program on that port?"
        ) from error
    if not isinstance(answer, dict):
        raise CoordinatorError(f"the answer ({status}) is not a JSON object")
    if status < 400:
        return answer
    refusal = answer.get("error")
    details: Mapping[str, Any] = refusal if isinstance(refusal, dict) else {}
    text = "; ".join(str(details[key]) for key in ("message", "fix") if details.get(key))
    raise CoordinatorError(text or f"the coordinator answered {status}")

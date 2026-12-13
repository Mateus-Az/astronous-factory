"""Calls a JSON interface over HTTP within limits of time and size, and reads what the host says about waiting."""

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import Message
from http.client import HTTPException
from typing import Any
from urllib.parse import urlencode

from astronous.common.clock import Clock
from astronous.delivery.host.model import HostError, HostUnavailableError
from astronous.delivery.host.secret import Secret

MAX_ANSWER_BYTES = 16 * 1024 * 1024
SECONDS_PER_CALL = 30.0
DEFAULT_WAIT = 60.0
LONGEST_WAIT = 24 * 3600.0
"""A host that asks for more is believed only up to here; the next call will be told again."""


@dataclass(frozen=True)
class Answer:
    status: int
    data: Any
    headers: Message

    @property
    def next(self) -> str:
        """The address of the next page, or an empty text."""
        match = re.search(r'<([^>]*)>;[^,]*\brel="?next\b', self.headers.get("Link", ""))
        return match[1] if match else ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to an address nobody configured."""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        return None


class Api:
    def __init__(self, base: str, token: Secret, clock: Clock) -> None:
        self._base = base
        self._token = token
        self._clock = clock
        self._blocked_until = 0.0
        self._opener = urllib.request.build_opener(_NoRedirect)

    def get(self, path: str, query: Mapping[str, str | int] | None = None, etag: str = "") -> Answer:
        """Read a path, or a whole address that a former answer gave. With `etag`, 304 means "not changed"."""
        address = path if path.startswith("http") else self._base + path
        if address != self._base and not address.startswith(self._base + "/"):
            raise HostError("the host gave a next page at another address; nothing was sent there")
        if query:
            address = f"{address}?{urlencode(query)}"
        return self._call("GET", address, None, {"If-None-Match": etag} if etag else {})

    def send(self, method: str, path: str, body: Mapping[str, Any]) -> Answer:
        return self._call(method, self._base + path, json.dumps(body).encode(), {})

    def _call(self, method: str, address: str, body: bytes | None, extra: Mapping[str, str]) -> Answer:
        if self._clock() < self._blocked_until:
            raise HostUnavailableError("the host's request limit is used up", self._blocked_until)
        headers = {
            "Authorization": f"Bearer {self._token.reveal()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "astronous-factory",
            "Content-Type": "application/json",
            **extra,
        }
        request = urllib.request.Request(address, body, headers, method=method)
        where = f"{method} {address.removeprefix(self._base).split('?')[0]}"
        try:
            with self._open(request) as response:
                status, received, content = response.status, response.headers, _read(response, where)
        except (OSError, HTTPException) as error:
            raise HostUnavailableError(f"{where}: no answer ({type(error).__name__})") from error
        if received.get("X-RateLimit-Remaining") == "0":
            self._blocked_until = self._reset(received)
        return self._interpret(where, Answer(status, _parse(content, status, where), received))

    def _open(self, request: urllib.request.Request) -> Any:
        try:
            return self._opener.open(request, timeout=SECONDS_PER_CALL)
        except urllib.error.HTTPError as refused:
            return refused

    def _interpret(self, where: str, answer: Answer) -> Answer:
        if answer.status == 304 or 200 <= answer.status < 300:
            return answer
        told = answer.data.get("message", "") if isinstance(answer.data, dict) else ""
        reason = f"{where}: {answer.status} {' '.join(str(told).split())[:300]}"
        if answer.status >= 500:
            raise HostUnavailableError(reason, self._asked_wait(answer.headers))
        if answer.status == 429 or (answer.status == 403 and _is_limit(answer.headers, str(told))):
            retry_at = max(self._asked_wait(answer.headers), self._blocked_until)
            raise HostUnavailableError(reason, retry_at or self._clock() + DEFAULT_WAIT)
        raise _refusal(answer.status, reason)

    def _asked_wait(self, headers: Message) -> float:
        seconds = headers.get("Retry-After", "")
        if not re.fullmatch(r"\d{1,9}", seconds):
            return 0.0
        return self._clock() + min(float(seconds), LONGEST_WAIT)

    def _reset(self, headers: Message) -> float:
        now, reset = self._clock(), headers.get("X-RateLimit-Reset", "")
        if not re.fullmatch(r"\d{1,12}", reset):
            return now + DEFAULT_WAIT
        return min(max(float(reset), now) + 1, now + LONGEST_WAIT)


class RefusedError(HostError):
    """The host understood the call and said no."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def _refusal(status: int, reason: str) -> HostError:
    if status == 401:
        return HostUnavailableError(f"{reason}; the token is wrong or expired")
    hints = {
        301: "; the repository moved: correct `repository`",
        403: "; the token needs access to contents, issues, pull requests and commit statuses",
        404: "; it does not exist, or the token may not see it",
    }
    return RefusedError(reason + hints.get(status, ""), status)


def _is_limit(headers: Message, told: str) -> bool:
    return (
        "Retry-After" in headers
        or headers.get("X-RateLimit-Remaining") == "0"
        or "rate limit" in told.lower()
    )


def _read(response: Any, where: str) -> bytes:
    deadline = time.monotonic() + SECONDS_PER_CALL
    content = bytearray()
    while chunk := response.read1(65536):
        content += chunk
        if len(content) > MAX_ANSWER_BYTES:
            raise HostError(f"{where}: the answer is larger than {MAX_ANSWER_BYTES} bytes")
        if time.monotonic() > deadline:
            raise HostUnavailableError(f"{where}: the answer took more than {SECONDS_PER_CALL:.0f} s")
    return bytes(content)


def _parse(content: bytes, status: int, where: str) -> Any:
    if not content.strip():
        return None
    try:
        return json.loads(content)
    except ValueError as error:
        if status >= 300:
            return None
        raise HostUnavailableError(f"{where}: the answer is not JSON") from error

"""Who may open the page: one time links and the sessions they start.

Only digests are stored, in one file that the command and the running panel share, so that a login survives a
restart and a second process can issue a link.
"""

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock
from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json

LINK_LIFETIME_S = 300.0
MAX_LINKS = 5
MAX_SESSIONS = 20


def make_token() -> str:
    return secrets.token_urlsafe(32)


@dataclass(frozen=True)
class Session:
    """Two halves: a cookie that scripts cannot read, and a key that other ports of this computer never receive."""

    cookie: str
    key: str


class Sessions:
    def __init__(
        self, file: Path, lifetime: float, clock: Clock, new_token: Callable[[], str] = make_token
    ) -> None:
        self._file = file
        self._lifetime = lifetime
        self._clock = clock
        self._new_token = new_token

    def issue_link(self) -> str:
        """Return a token that starts one session within five minutes."""
        token = self._new_token()
        with exclusive_lock(self._lock):
            links, sessions = self._read()
            links = [*links, {"digest": _digest(token), "expires": self._clock() + LINK_LIFETIME_S}]
            self._write(links[-MAX_LINKS:], sessions)
        return token

    def enter(self, token: str) -> Session | None:
        """Spend a link and start a session; return nothing when the link is unknown, used or too old."""
        digest = _digest(token)
        with exclusive_lock(self._lock):
            links, sessions = self._read()
            left = [link for link in links if not hmac.compare_digest(link["digest"], digest)]
            if len(left) == len(links):
                return None
            session = Session(self._new_token(), self._new_token())
            entry = {
                "cookie": _digest(session.cookie),
                "key": _digest(session.key),
                "expires": self._clock() + self._lifetime,
            }
            self._write(left, [*sessions, entry][-MAX_SESSIONS:])
        return session

    def accepts(self, given: Session) -> bool:
        return any(_matches(entry, given) for entry in self._read()[1])

    def leave(self, given: Session) -> None:
        with exclusive_lock(self._lock):
            links, sessions = self._read()
            self._write(links, [entry for entry in sessions if not _matches(entry, given)])

    @property
    def _lock(self) -> Path:
        return self._file.with_suffix(".lock")

    def _read(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Return what has not expired."""
        stored, now = read_json(self._file, {"links": [], "sessions": []}), self._clock()
        try:
            links = [item for item in stored["links"] if item["expires"] > now]
            sessions = [item for item in stored["sessions"] if item["expires"] > now]
        except (KeyError, TypeError) as error:
            raise StateError(f"{self._file} is damaged; delete it and ask for a new link") from error
        return links, sessions

    def _write(self, links: list[dict[str, Any]], sessions: list[dict[str, Any]]) -> None:
        write_json(self._file, {"links": links, "sessions": sessions})


def _matches(entry: dict[str, Any], given: Session) -> bool:
    # Both halves are always compared, so the time does not tell which one was right.
    cookie = hmac.compare_digest(str(entry.get("cookie")), _digest(given.cookie))
    key = hmac.compare_digest(str(entry.get("key")), _digest(given.key))
    return cookie and key


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()

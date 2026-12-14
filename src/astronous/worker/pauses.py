"""Accounts whose provider refused work, kept until the coordinator knows."""

import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.worker.model import Outcome


@dataclass(frozen=True)
class AccountPause:
    account: str
    reason: str
    until: float | None
    """None: only a person can resume the account."""

    def to_dict(self, now: float) -> dict[str, Any]:
        paused_for_s = None if self.until is None else max(0.0, self.until - now)
        return {"id": self.account, "reason": self.reason, "paused_for_s": paused_for_s}


class Pauses:
    def __init__(self) -> None:
        self._waiting: Mapping[str, AccountPause] = {}
        self._lock = threading.Lock()

    def add(self, account: str, outcome: Outcome, now: float) -> None:
        wait_s = outcome.not_before_s
        pause = AccountPause(account, outcome.cause.value, None if wait_s is None else now + wait_s)
        with self._lock:
            self._waiting = {**self._waiting, account: pause}

    def waiting(self) -> tuple[AccountPause, ...]:
        with self._lock:
            return tuple(self._waiting[name] for name in sorted(self._waiting))

    def sent(self, pauses: tuple[AccountPause, ...]) -> None:
        with self._lock:
            self._waiting = {name: item for name, item in self._waiting.items() if item not in pauses}

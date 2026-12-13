"""How much of each account is used: asked with the declared program, or told by the agents themselves.

It keeps the last reading of each window until the coordinator has it. Whether an account takes work is decided there.
"""

import logging
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.adapters import AdapterDefinition, QuotaReadingRule, WindowReading, read_quota
from astronous.adapters.environment import allowed
from astronous.adapters.model import render
from astronous.common.clock import Clock
from astronous.common.errors import AdapterError
from astronous.observability.bounded_process import run_bounded
from astronous.worker.model import MachineSettings

LOG = logging.getLogger(__name__)
TIMEOUT_S = 30.0


@dataclass(frozen=True)
class _Told:
    reading: WindowReading
    at: float


class QuotaBoard:
    """Readings that wait to be sent. A newer one replaces the one that waits."""

    def __init__(self) -> None:
        self._waiting: dict[tuple[str, str], _Told] = {}
        self._lock = threading.Lock()

    def add(self, account: str, readings: Mapping[str, WindowReading], now: float) -> None:
        with self._lock:
            self._waiting |= {(account, window): _Told(item, now) for window, item in readings.items()}

    def waiting(self) -> Mapping[tuple[str, str], _Told]:
        with self._lock:
            return dict(self._waiting)

    def sent(self, told: Mapping[tuple[str, str], _Told]) -> None:
        with self._lock:
            self._waiting = {name: item for name, item in self._waiting.items() if told.get(name) is not item}


def to_notes(told: Mapping[tuple[str, str], _Told], now: float) -> list[dict[str, Any]]:
    """Return one note per account, as a heartbeat carries it."""
    notes: dict[str, dict[str, Any]] = {}
    for (account, window), item in sorted(told.items(), key=lambda entry: entry[0]):
        notes.setdefault(account, {})[window] = {
            "used_percent": item.reading.used_percent,
            "resets_at": item.reading.resets_at,
            "age_s": round(max(0.0, now - item.at), 3),
        }
    return [{"id": account, "windows": windows} for account, windows in notes.items()]


class QuotaQuestions:
    """Runs the declared program once per account and pause, one at a time."""

    def __init__(
        self,
        board: QuotaBoard,
        clock: Clock,
        environ: Mapping[str, str] = os.environ,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        self._board = board
        self._clock = clock
        self._environ = allowed(environ)
        self._timeout_s = timeout_s
        self._asked: dict[str, float] = {}

    def ask(self, settings: MachineSettings) -> bool:
        """Ask about every account whose turn came; tell whether one answered."""
        answered = False
        for account, name in sorted(settings.adapter_of.items()):
            definition = settings.adapters.get(name)
            rule = definition.quota_reading if definition else None
            if not definition or not rule or not rule.command or not self._is_due(account, rule):
                continue
            # Noted before the answer, so that a program that fails is not asked more often than one that works.
            self._asked[account] = self._clock()
            try:
                readings = self._read(definition, rule, settings.homes.get(account, ""))
            except AdapterError as error:
                LOG.warning("the quota of %s was not read: %s", account, error)
                continue
            self._board.add(account, readings, self._clock())
            answered = True
        return answered

    def _is_due(self, account: str, rule: QuotaReadingRule) -> bool:
        asked = self._asked.get(account)
        return asked is None or self._clock() - asked >= rule.every_s

    def _read(
        self, definition: AdapterDefinition, rule: QuotaReadingRule, account_home: str
    ) -> Mapping[str, WindowReading]:
        values = {"account_home": account_home}
        environment = {
            name: render((text,), values)[0]
            for name, text in definition.environment.items()
            if text.replace("{account_home}", "").count("{") == 0
        }
        done = run_bounded(
            render(rule.command, values), timeout_s=self._timeout_s, environ={**self._environ, **environment}
        )
        if not done.clean:
            raise AdapterError(
                f"{rule.command[0]} did not answer within {self._timeout_s:g} s"
                if done.timed_out
                else f"{rule.command[0]} ended with {done.exit_code}"
            )
        readings = read_quota(rule, done.output.decode("utf-8", "replace"))
        if not readings:
            raise AdapterError(f"nothing that {rule.command[0]} printed has the fields of `windows`")
        return readings

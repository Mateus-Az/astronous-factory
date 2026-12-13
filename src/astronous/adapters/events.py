"""Reads what an agent reported: structured events in, signals out, and why it ended. Pure.

Prose is never interpreted. An agent may be writing about quotas, so only a declared event, or a declared exit
code together with its error output, says that a provider refused.
"""

import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any

from astronous.adapters.model import AdapterDefinition, Match, PauseRule

_LAUNCH_EXIT_CODES = (126, 127)
"""What `sh` answers when a command is missing or cannot be executed."""
_FIRST_MILLISECOND_STAMP = 1e11
"""Above it an epoch is in milliseconds: in seconds it would be past the year 5000."""


class Cause(StrEnum):
    """Why a piece of work ended. The adapters decide the first six, the worker adds the rest."""

    OK = "ok"
    EXIT = "exit"
    CRASH = "crash"
    LAUNCH = "launch"
    QUOTA = "quota"
    LOGIN = "login"
    INVALID_OUTPUT = "invalid_output"
    SILENCE = "silence"
    TIMEOUT = "timeout"
    MEMORY = "memory"
    STOPPED = "stopped"


@dataclass(frozen=True)
class Pause:
    """The provider refused this account."""

    cause: Cause
    reset_at: float | None = None
    default_s: float | None = None

    def seconds_from(self, now: float) -> float | None:
        """Return how long to wait, or None when only a person can resume the account."""
        if self.reset_at is not None and self.reset_at > now:
            return self.reset_at - now
        return self.default_s


@dataclass(frozen=True)
class Signals:
    session: str = ""
    ended: bool = False
    pause: Pause | None = None
    usage: Mapping[str, Any] = field(default_factory=dict)


def read_events(lines: Iterable[str]) -> Iterable[Mapping[str, Any]]:
    """Return the lines that are JSON objects. Other lines are noise of the program, not events."""
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            yield event


def fold(definition: AdapterDefinition, signals: Signals, event: Mapping[str, Any]) -> Signals:
    """Add what one event says to what is already known."""
    session = _field(event, definition.session_field)
    if isinstance(session, str) and session:
        signals = replace(signals, session=session)
    if _matches(event, definition.ended):
        signals = replace(signals, ended=True)
    if _matches(event, definition.usage_event):
        usage = _field(event, definition.usage_field)
        signals = replace(signals, usage=usage if isinstance(usage, dict) else {})
    for cause, rule in ((Cause.QUOTA, definition.quota), (Cause.LOGIN, definition.login)):
        if rule and _matches(event, rule.event):
            signals = replace(signals, pause=_pause(cause, rule, event))
    return signals


def with_exit(
    definition: AdapterDefinition, signals: Signals, exit_code: int | None, error_output: str
) -> Signals:
    """Add what the exit code and the error output say together."""
    for cause, rule in ((Cause.QUOTA, definition.quota), (Cause.LOGIN, definition.login)):
        if rule and exit_code in rule.exit_codes and rule.error_output in error_output:
            return replace(signals, pause=_pause(cause, rule, {}))
    return signals


def cause_of_end(definition: AdapterDefinition, signals: Signals, exit_code: int | None) -> Cause:
    """Say why an agent ended. A process that is gone without its final event crashed, whatever its exit code."""
    finished = exit_code == 0 and (signals.ended or definition.ended is None)
    if finished:
        return Cause.OK
    if signals.pause:
        return signals.pause.cause
    if exit_code in _LAUNCH_EXIT_CODES:
        return Cause.LAUNCH
    if exit_code is None or (definition.ended is not None and not signals.ended):
        return Cause.CRASH
    return Cause.EXIT


def _pause(cause: Cause, rule: PauseRule, event: Mapping[str, Any]) -> Pause:
    return Pause(cause, _moment(_field(event, rule.reset_field)), rule.pause_s)


def _matches(event: Mapping[str, Any], expected: Match | None) -> bool:
    return expected is not None and all(_field(event, name) == value for name, value in expected.items())


def _field(event: Mapping[str, Any], path: str) -> Any:
    value: Any = event
    for name in path.split(".") if path else ():
        value = value.get(name) if isinstance(value, Mapping) else None
    return value if path else None


def _moment(value: Any) -> float | None:
    """Return epoch seconds from a number, in seconds or milliseconds, or from an ISO 8601 text with its zone."""
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return _iso_moment(value)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value) / 1000 if value > _FIRST_MILLISECOND_STAMP else float(value)


def _iso_moment(text: str) -> float | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None

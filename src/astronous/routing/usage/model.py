"""Plain values of the usage module: tokens, calls, runs and quota readings.

Holds data and arithmetic only. It reads no file and decides nothing.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields
from typing import Any

UNTRACKED = "(untracked)"
"""Task name for usage that no task rule could attribute."""


@dataclass(frozen=True)
class Tokens:
    """Token counts of one call or a sum of calls."""

    input: int = 0
    """Prompt tokens that were not served from the cache."""
    output: int = 0
    cache_write: int = 0
    cache_read: int = 0
    reasoning: int = 0
    """Informational: already counted inside `output`, never added on top."""

    def __add__(self, other: Tokens) -> Tokens:
        return Tokens(**{f.name: getattr(self, f.name) + getattr(other, f.name) for f in fields(self)})

    @property
    def fresh(self) -> int:
        """Tokens that were computed, not read back from the cache."""
        return self.input + self.output + self.cache_write

    @property
    def total(self) -> int:
        return self.fresh + self.cache_read

    @property
    def prompt(self) -> int:
        """Size of the context the model saw."""
        return self.input + self.cache_write + self.cache_read


@dataclass(frozen=True)
class Call:
    """One model response, as read from a log."""

    provider: str
    account: str
    task: str
    model: str
    effort: str | None
    at: float
    tokens: Tokens
    origin: str


@dataclass(frozen=True)
class Run:
    """All calls of one task in one session with one model and effort."""

    task: str
    provider: str
    account: str
    model: str
    effort: str | None
    kind: str
    origin: str
    start: float
    end: float
    minutes: float
    tokens: Tokens
    cost_usd: float
    cost_partial: bool
    """True when some tokens had no tariff, so `cost_usd` is a lower bound."""
    unpriced_tokens: int
    long_context_calls: int
    quota_delta_pct: float | None = None
    """Approximate share of the quota this run used; None when never measured."""

    @property
    def key(self) -> tuple[str, str, str, str, str, str | None]:
        return (self.provider, self.account, self.task, self.origin, self.model, self.effort)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(data: dict[str, Any]) -> Run:
        """Raises:
        ValueError: a field is missing or has the wrong type.
        """
        try:
            _check_types(data, _RUN_TYPES, "run record")
            _check_counts(data["tokens"])
            return Run(**{**data, "tokens": Tokens(**data["tokens"])})
        except (KeyError, TypeError) as error:
            raise ValueError(f"run record is incomplete: {error}") from error


@dataclass(frozen=True)
class Reading:
    """The used share of one quota window of one account, at one moment."""

    read_at: float
    provider: str
    account: str
    window: str
    used_pct: float
    resets_at: float | None
    source: str

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.provider, self.account, self.window, round(self.read_at))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(data: dict[str, Any]) -> Reading:
        """Raises:
        ValueError: a field is missing or has the wrong type.
        """
        try:
            _check_types(data, _READING_TYPES, "quota reading")
            return Reading(**data)
        except TypeError as error:
            raise ValueError(f"quota reading is incomplete: {error}") from error


_NUMBER, _COUNT, _TEXT, _FLAG = "number", "count", "text", "flag"
_RUN_TYPES: dict[str, tuple[str, bool]] = {
    "task": (_TEXT, False),
    "provider": (_TEXT, False),
    "account": (_TEXT, False),
    "model": (_TEXT, False),
    "effort": (_TEXT, True),
    "kind": (_TEXT, False),
    "origin": (_TEXT, False),
    "start": (_NUMBER, False),
    "end": (_NUMBER, False),
    "minutes": (_NUMBER, False),
    "cost_usd": (_NUMBER, False),
    "cost_partial": (_FLAG, False),
    "unpriced_tokens": (_COUNT, False),
    "long_context_calls": (_COUNT, False),
    "quota_delta_pct": (_NUMBER, True),
}
_READING_TYPES: dict[str, tuple[str, bool]] = {
    "read_at": (_NUMBER, False),
    "provider": (_TEXT, False),
    "account": (_TEXT, False),
    "window": (_TEXT, False),
    "used_pct": (_NUMBER, False),
    "resets_at": (_NUMBER, True),
    "source": (_TEXT, False),
}


def _check_types(data: Any, expected: dict[str, tuple[str, bool]], what: str) -> None:
    """Refuse a record whose present values have the wrong type, so a bad file fails here and not in a sort later."""
    if not isinstance(data, dict):
        raise TypeError(f"{what} must be an object")
    for name, (kind, optional) in expected.items():
        value = data.get(name)
        if name in data and not (value is None and optional or _fits(kind, value)):
            raise TypeError(f"{what}: `{name}` must be a {kind}, got {value!r}")


def _check_counts(tokens: Any) -> None:
    if not isinstance(tokens, dict) or not all(_fits(_COUNT, value) for value in tokens.values()):
        raise TypeError("run record: `tokens` must map each count to a whole number")


def _fits(kind: str, value: Any) -> bool:
    if kind == _FLAG:
        return isinstance(value, bool)
    if kind == _TEXT:
        return isinstance(value, str)
    if isinstance(value, bool):
        return False
    if kind == _COUNT:
        return isinstance(value, int)
    return isinstance(value, int) or isinstance(value, float) and math.isfinite(value)

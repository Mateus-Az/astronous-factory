"""Reads mappings a person wrote: every unknown key or wrong type is an error that names its place."""

import math
from collections.abc import Mapping
from typing import Any

from astronous.common.errors import ConfigError
from astronous.config.units import parse_duration


class Fields:
    """One mapping of a configuration file. Each reader returns its default when the key is absent."""

    def __init__(self, where: str, value: Any, known: frozenset[str]) -> None:
        self.where = where
        if not isinstance(value, Mapping):
            raise ConfigError(f"{where}: must be a mapping with {', '.join(sorted(known))}")
        self._values = value
        unknown = sorted(str(key) for key in value if key not in known)
        if unknown:
            raise ConfigError(f"{where}: unknown key {unknown[0]!r}; known: {', '.join(sorted(known))}")

    def has(self, key: str) -> bool:
        return self._values.get(key) is not None

    def raw(self, key: str) -> Any:
        return self._values.get(key)

    def text(self, key: str, default: str | None = None) -> str:
        """Return a text; without a default the key is required and cannot be blank."""
        value = self._values.get(key)
        if value is None and default is not None:
            return default
        if not isinstance(value, str) or not value.strip():
            raise self.error(key, "must be a text that is not empty")
        return value

    def texts(self, key: str, default: tuple[str, ...] = ()) -> tuple[str, ...]:
        value = self._values.get(key)
        if value is None:
            return default
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            raise self.error(key, "must be a list of texts; quote numbers")
        return tuple(value)

    def commands(self, key: str) -> tuple[tuple[str, ...], ...]:
        value = self._values.get(key) or []
        if not isinstance(value, list):
            raise self.error(key, "must be a list of commands")
        return tuple(Fields(f"{self.where}.{key}", {"command": item}, _COMMAND).command() for item in value)

    def command(self) -> tuple[str, ...]:
        found = self.texts("command")
        if not found:
            raise self.error("command", "must be a list with a program and its arguments")
        return found

    def text_by_name(self, key: str) -> dict[str, str]:
        value = self._values.get(key)
        if value is None:
            return {}
        if not isinstance(value, Mapping) or not all(
            isinstance(name, str) and isinstance(text, str) for name, text in value.items()
        ):
            raise self.error(key, "must be a mapping of texts; quote numbers")
        return dict(value)

    def number(self, key: str, default: float, *, above: float = 0.0, maximum: float = math.inf) -> float:
        value = self._values.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise self.error(key, "must be a number")
        if not above < value <= maximum:
            raise self.error(
                key, f"must be above {above:g}" + (f" and at most {maximum:g}" if maximum < math.inf else "")
            )
        return float(value)

    def whole(self, key: str, default: int, *, maximum: int) -> int:
        value: object = self._values.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise self.error(key, f"must be a whole number from 1 to {maximum}")
        return value

    def duration(self, key: str, default: str) -> float:
        try:
            seconds = parse_duration(self._values.get(key, default))
        except ConfigError as error:
            raise self.error(key, str(error)) from error
        if not seconds:
            raise self.error(key, "must be longer than zero")
        return seconds

    def error(self, key: str, problem: str) -> ConfigError:
        return ConfigError(f"{self.where}.{key}: {problem}")


_COMMAND = frozenset({"command"})

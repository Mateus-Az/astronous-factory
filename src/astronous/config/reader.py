"""Reads typed values out of one mapping. A wrong value becomes a problem and a harmless stand-in, so reading goes on."""

import re
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from typing import Any, TypeVar

from astronous.common.errors import ConfigError
from astronous.common.names import problem_of
from astronous.config import units
from astronous.config.document import Node
from astronous.config.problems import Problems, unknown

_Value = TypeVar("_Value")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_LARGEST_EXIT_CODE = 0xFFFFFFFF
"""Windows reports why a program could not start with such numbers; a missing library is 3221225781."""
_PLACEHOLDER = re.compile(r"\{([A-Za-z_]+)\}")


class Reader:
    """One mapping of the file. `close` refuses the keys that nobody asked for."""

    def __init__(self, node: Node | None, path: str, problems: Problems) -> None:
        self._problems = problems
        self._asked: set[str] = set()
        self.path = path
        self.line = node.line if node else 1
        self._entries: dict[str, Node] = {}
        if node is not None and isinstance(node.value, dict):
            self._entries = node.value
        elif node is not None and node.value is not None:
            problems.add(node.line, path, "must be a mapping of names to values")

    def has(self, key: str) -> bool:
        self._asked.add(key)
        return key in self._entries

    def node(self, key: str) -> Node | None:
        self._asked.add(key)
        return self._entries.get(key)

    def plain(self) -> dict[str, Any]:
        """Return the whole mapping as written, for a module that gives it a meaning."""
        return {key: node.plain() for key, node in self._entries.items()}

    def child(self, key: str) -> "Reader":
        return Reader(self.node(key), self.at(key), self._problems)

    def chosen_names(self) -> tuple[str, ...]:
        """Return the names the user chose. They become parts of paths and addresses, so odd ones are refused."""
        for name in self._entries:
            self._asked.add(name)
            if not _NAME.fullmatch(name):
                self.refuse(
                    name, "a name starts with a letter or digit and uses only those, `.`, `_` and `-`"
                )
            elif problem := problem_of(name, self._entries):
                self.refuse(name, f"{problem}; choose another name")
        return tuple(name for name in self._entries if _NAME.fullmatch(name))

    def children(self) -> Iterator[tuple[str, "Reader"]]:
        for name in self.chosen_names():
            yield name, self.child(name)

    def text(self, key: str, default: str | None = None) -> str:
        """Read a text. Like every reader below, a default of None makes the key required."""
        return self._read(key, default, _text, "")

    def flag(self, key: str, default: bool) -> bool:
        return self._read(key, default, _flag, default)

    def whole(self, key: str, default: int, least: int = 1) -> int:
        return self._read(key, default, lambda value: _whole(value, least), default)

    def percent(self, key: str) -> float:
        return self._read(key, None, units.parse_percent, 0.0)

    def duration(self, key: str, default: str) -> float:
        fallback = units.parse_duration(default)
        return self._read(key, fallback, units.parse_duration, fallback)

    def names(self, key: str, default: tuple[str, ...] | None = ()) -> tuple[str, ...]:
        return self._read(key, default, _names, ())

    def exit_codes(self, key: str) -> tuple[int, ...]:
        return self._read(key, (), _exit_codes, ())

    def command(
        self, key: str, placeholders: Iterable[str], default: tuple[str, ...] | None = None
    ) -> tuple[str, ...]:
        """Read a list of arguments. A string is refused: splitting it would need a shell."""
        command = self._read(key, default, _command, ())
        for argument in command:
            self.check_placeholders(key, argument, placeholders)
        return command

    def resources(self, key: str) -> dict[str, int]:
        """Read amounts by resource name; memory and disk come back in bytes."""
        section = self.child(key)
        return {
            name: section._read(name, None, partial(units.parse_amount, name), 0)
            for name in section.chosen_names()
        }

    def check_placeholders(self, key: str, text: str, allowed: Iterable[str]) -> None:
        accepted = sorted(allowed)
        for name in _PLACEHOLDER.findall(text):
            if name not in accepted:
                self.refuse(key, unknown("placeholder", name, accepted))

    def check_choice(self, key: str, value: str, kind: str, known: Iterable[str]) -> None:
        """Refuse a reference to something that does not exist. An empty value was already reported."""
        names = list(known)
        if value and value not in names:
            self.refuse(key, unknown(kind, value, names))

    def refuse(self, key: str, defect: str) -> None:
        self._problems.add(self._line_of(key), self.at(key), defect)

    def warn(self, key: str, defect: str) -> None:
        self._problems.warn(self._line_of(key), self.at(key), defect)

    def is_sound(self) -> bool:
        """Tell whether nothing under this path was refused, so that a conclusion about it means something."""
        return not any(f"{path}.".startswith(f"{self.path}.") for path in self._problems.paths)

    def close(self) -> None:
        for key in sorted(set(self._entries) - self._asked):
            self.refuse(key, unknown("key", key, self._asked))

    def at(self, key: str) -> str:
        return ".".join(filter(None, (self.path, key)))

    def _line_of(self, key: str) -> int:
        return self._entries[key].line if key in self._entries else self.line

    def _read(
        self, key: str, default: _Value | None, parse: Callable[[Any], _Value], stand_in: _Value
    ) -> _Value:
        node = self.node(key)
        if node is None:
            if default is None:
                self.refuse(key, "is required")
                return stand_in
            return default
        try:
            return parse(node.plain())
        except ConfigError as error:
            self.refuse(key, str(error))
            return stand_in


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"must be a text, not {value!r}")
    return value


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"must be true or false, not {value!r}")
    return value


def _whole(value: Any, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ConfigError(f"must be a whole number, {least} or more, not {value!r}")
    return int(value)


def _names(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"must be a list of names, not {value!r}")
    return tuple(value)


def _exit_codes(value: Any) -> tuple[int, ...]:
    if not isinstance(value, list) or not all(
        type(item) is int and 1 <= item <= _LARGEST_EXIT_CODE for item in value
    ):
        raise ConfigError(f"must be a list of exit codes from 1 up, such as [2, 75], not {value!r}")
    return tuple(value)


def _command(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        raise ConfigError("must be a list of arguments, such as [npm, test]; no shell runs it")
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"must be a list of texts that starts with a program, not {value!r}; quote numbers")
    return tuple(value)

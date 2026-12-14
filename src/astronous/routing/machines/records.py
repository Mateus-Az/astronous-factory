"""Builds dataclasses from untrusted mappings: configuration, requests and stored state. Holds no machine rule."""

import math
from collections.abc import Callable, Mapping
from dataclasses import MISSING, Field, fields
from functools import cache
from types import NoneType, UnionType
from typing import Any, ClassVar, Literal, Protocol, TypeVar, get_args, get_origin, get_type_hints

from astronous.common.errors import ConfigError


class _Dataclass(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[Any]]]


Record = TypeVar("Record", bound=_Dataclass)


def finite_number(value: object) -> float | None:
    """Return a usable number, or None: a NaN or a text must never pass for a reading."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def build(record: type[Record], data: object, where: str) -> Record:
    """Build a record, refusing unknown keys, missing keys, wrong types and negative numbers.

    Raises:
        ConfigError: The message starts with `where` and names the key to fix.
    """
    if not isinstance(data, Mapping):
        raise ConfigError(f"{where}: expected a mapping, got {type(data).__name__}")
    hints, required = _shape(record)
    if unknown := sorted(str(key) for key in data if key not in hints):
        raise ConfigError(f"{where}: unknown key {', '.join(unknown)}; use {', '.join(hints)}")
    if missing := sorted(required - data.keys()):
        raise ConfigError(f"{where}: missing {', '.join(missing)}")
    values = {key: _convert(hints[key], value, f"{where}.{key}") for key, value in data.items()}
    return record(**values)


@cache
def _shape(record: type[_Dataclass]) -> tuple[dict[str, Any], frozenset[str]]:
    required = (
        item.name for item in fields(record) if item.default is MISSING and item.default_factory is MISSING
    )
    return get_type_hints(record), frozenset(required)


def _convert(hint: Any, value: object, where: str) -> object:
    if _is_list_of(hint) and isinstance(value, list | tuple):
        return tuple(_convert(get_args(hint)[0], item, where) for item in value)
    if not _matcher(hint)(value):
        raise ConfigError(f"{where}: {value!r} is not valid; expected {_describe(hint)}")
    return value


@cache
def _is_list_of(hint: Any) -> bool:
    return get_origin(hint) is tuple


@cache
def _matcher(hint: Any) -> Callable[[object], bool]:
    """Compile a type hint into a check once: restoring a thousand stored records must not inspect hints again."""
    if isinstance(hint, UnionType):
        options = tuple(_matcher(option) for option in get_args(hint))
        return lambda value: any(option(value) for option in options)
    if get_origin(hint) is Literal:
        allowed = get_args(hint)
        return lambda value: value in allowed
    if hint is float:
        return _is_amount
    if hint is int:
        return lambda value: _is_amount(value) and isinstance(value, int)
    if isinstance(hint, type):
        return lambda value: isinstance(value, hint)
    return lambda value: False


def _is_amount(value: object) -> bool:
    number = finite_number(value)
    return number is not None and number >= 0


def _describe(hint: Any) -> str:
    if isinstance(hint, UnionType):
        return " or ".join(_describe(option) for option in get_args(hint))
    if get_origin(hint) is Literal:
        return "one of " + ", ".join(map(str, get_args(hint)))
    if get_origin(hint) is tuple:
        return "a list"
    names = {int: "a whole number of zero or more", float: "a number of zero or more", NoneType: "null"}
    return names.get(hint, str(getattr(hint, "__name__", hint)))

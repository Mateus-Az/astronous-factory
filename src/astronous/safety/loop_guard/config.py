"""Reads the loop guard configuration: bundled defaults, then the user's file on top.

It validates shape and compiles patterns; it decides nothing.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

BUNDLED_CONFIG = Path(__file__).with_name("defaults.yaml")
GUIDANCE_KEYS = ("same_call", "same_error", "no_change", "missing_worktree", "halt")


@dataclass(frozen=True)
class Config:
    enabled: bool
    window: int
    read_repeat_limit: int
    repeat_limit: int
    waiting_multiplier: int
    error_limit: int
    interrupt_margin: int
    stall_steps: int
    stall_minutes: float
    cycle_limit: int
    cycle_validity_hours: float
    retention_days: float
    notes_files: tuple[str, ...]
    read_tools: frozenset[str]
    write_tools: frozenset[str]
    shell_tools: frozenset[str]
    command_keys: tuple[str, ...]
    write_command: Pattern[str]
    read_command: Pattern[str]
    waiting_command: Pattern[str]
    waiting_output: Pattern[str]
    error_line: Pattern[str]
    clean_line: Pattern[str]
    noise: tuple[Pattern[str], ...]
    guidance: Mapping[str, str]


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"loop_guard: `{name}` must be true or false")
    return value


def _count(minimum: int) -> Callable[[Any, str], int]:
    def parse(value: Any, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ConfigError(f"loop_guard: `{name}` must be a whole number of at least {minimum}")
        return int(value)

    return parse


def _positive(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not value > 0:  # NaN fails
        raise ConfigError(f"loop_guard: `{name}` must be a number above zero")
    return float(value)


def _texts(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"loop_guard: `{name}` must be a list of non-empty strings")
    return value


def _names(value: Any, name: str) -> frozenset[str]:
    return frozenset(item.lower() for item in _texts(value, name))


def _keys(value: Any, name: str) -> tuple[str, ...]:
    return tuple(_texts(value, name))


def _pattern(value: Any, name: str) -> Pattern[str]:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"loop_guard: `{name}` must be a regular expression")
    try:
        return re.compile(value, re.IGNORECASE)
    except re.error as error:
        raise ConfigError(f"loop_guard: `{name}` is not a valid regular expression: {error}") from error


def _patterns(value: Any, name: str) -> tuple[Pattern[str], ...]:
    return tuple(_pattern(item, name) for item in _texts(value, name))


def _guidance(value: Any, name: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"loop_guard: `{name}` must map {', '.join(GUIDANCE_KEYS)} to text")
    missing = [key for key in GUIDANCE_KEYS if not isinstance(value.get(key), str) or not value[key].strip()]
    if missing:
        raise ConfigError(f"loop_guard: `{name}` has no text for {', '.join(missing)}")
    return {key: " ".join(value[key].split()) for key in GUIDANCE_KEYS}


_PARSERS: dict[str, Callable[[Any, str], Any]] = {
    "enabled": _flag,
    "window": _count(2),
    "read_repeat_limit": _count(2),
    "repeat_limit": _count(2),
    "waiting_multiplier": _count(1),
    "error_limit": _count(2),
    "interrupt_margin": _count(0),
    "stall_steps": _count(1),
    "stall_minutes": _positive,
    "cycle_limit": _count(1),
    "cycle_validity_hours": _positive,
    "retention_days": _positive,
    "notes_files": _keys,
    "read_tools": _names,
    "write_tools": _names,
    "shell_tools": _names,
    "command_keys": _keys,
    "write_command": _pattern,
    "read_command": _pattern,
    "waiting_command": _pattern,
    "waiting_output": _pattern,
    "error_line": _pattern,
    "clean_line": _pattern,
    "noise": _patterns,
    "guidance": _guidance,
}


def parse_config(raw: Mapping[str, Any]) -> Config:
    """Validate a complete mapping and compile its patterns.

    Raises:
        ConfigError: A key is unknown, missing or has the wrong type, or a pattern does not compile.
    """
    unknown = sorted(set(raw) - set(_PARSERS))
    if unknown:
        raise ConfigError(f"loop_guard: unknown key(s) {unknown}; allowed: {sorted(_PARSERS)}")
    missing = [name for name in _PARSERS if name not in raw]
    if missing:
        raise ConfigError(f"loop_guard: missing key(s) {missing}")
    parsed = {name: parse(raw[name], name) for name, parse in _PARSERS.items()}
    return Config(**parsed)


def load_config(user_file: Path | None = None) -> Config:
    """Return the bundled defaults with the keys of `user_file` laid over them.

    Raises:
        ConfigError: The user's file is not a mapping, or any value is invalid.
    """
    merged = dict(read_yaml(BUNDLED_CONFIG, {}))
    user = read_yaml(user_file, {}) if user_file else {}
    if user is None:
        user = {}
    if not isinstance(user, Mapping):
        raise ConfigError(f"{user_file} must hold a mapping of loop_guard settings")
    guidance = merged["guidance"]
    merged.update(user)
    if isinstance(user.get("guidance"), Mapping):
        merged["guidance"] = {**guidance, **user["guidance"]}
    return parse_config(merged)

"""Reads the output_digest configuration: bundled defaults, the user's file, then explicit overrides.

It validates shape and compiles patterns; it decides nothing.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path

BUNDLED_CONFIG = Path(__file__).with_name("defaults.yaml")
_MINIMUMS = {
    "max_bytes": 1,
    "max_lines": 1,
    "head_lines": 1,
    "tail_lines": 1,
    "max_errors": 0,
    "head_width": 1,
    "error_width": 1,
    "min_summary_bytes": 1,
    "name_max_chars": 1,
    "repeat_window_minutes": 1,
    "index_tail_bytes": 1024,
}
_NEVER_MATCHES = "(?!)"


@dataclass(frozen=True)
class BlockRule:
    """An error that spans lines."""

    start: Pattern[str]
    closing_line: bool


@dataclass(frozen=True)
class Rules:
    """What counts as an error line, and how two errors are compared."""

    error: Pattern[str]
    benign: Pattern[str]
    progress: Pattern[str]
    hard_error: Pattern[str]
    noise: tuple[Pattern[str], ...]
    blocks: tuple[BlockRule, ...]


@dataclass(frozen=True)
class Settings:
    max_bytes: int
    max_lines: int
    head_lines: int
    tail_lines: int
    max_errors: int
    head_width: int
    error_width: int
    min_summary_bytes: int
    name_max_chars: int
    repeat_window_minutes: int
    index_tail_bytes: int
    off_values: frozenset[str]
    log_dir: Path | None
    rules: Rules


def load_settings(
    environ: Mapping[str, str] = os.environ, overrides: Mapping[str, Any] | None = None
) -> Settings:
    """Return the settings: bundled defaults, then `$ASTRONOUS_HOME/config/output_digest.yaml`, then `overrides`.

    Raises:
        ConfigError: A key is unknown, or a value has the wrong shape or is not a valid pattern. A wrong value in the
            user's file is reported with the name of the file, even when `overrides` replaces it.
    """
    merged: dict[str, Any] = dict(read_yaml(BUNDLED_CONFIG, {}))
    user_file = config_path("output_digest", environ)
    user = read_yaml(user_file, {}) or {}
    if not isinstance(user, dict):
        raise ConfigError(f"output_digest: {user_file} must hold a mapping of settings")
    try:
        merged = _overlay(merged, user)
        if user:
            _build(merged)
    except (ConfigError, TypeError, ValueError, RuntimeError) as error:
        raise ConfigError(f"{user_file}: {error}") from error
    return _build(_overlay(merged, overrides or {}))


def _overlay(base: Mapping[str, Any], layer: Mapping[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(layer) - set(base))
    if unknown:
        raise ConfigError(
            f"output_digest: unknown setting(s) {', '.join(unknown)}; see docs/modules/output_digest.md"
        )
    return {**base, **layer}


def _build(values: Mapping[str, Any]) -> Settings:
    numbers = {name: _integer(values[name], name, minimum) for name, minimum in _MINIMUMS.items()}
    off_values = frozenset(str(item).lower() for item in _texts(values["off_values"], "off_values"))
    return Settings(
        off_values=off_values, log_dir=_directory(values["log_dir"]), rules=_rules(values), **numbers
    )


def _rules(values: Mapping[str, Any]) -> Rules:
    return Rules(
        error=_pattern(
            _texts(values["error_patterns"], "error_patterns")
            + _texts(values["extra_error_patterns"], "extra_error_patterns"),
            "error_patterns",
        ),
        benign=_pattern(_texts(values["benign_patterns"], "benign_patterns"), "benign_patterns"),
        progress=_pattern(_texts(values["progress_patterns"], "progress_patterns"), "progress_patterns"),
        hard_error=_pattern(
            _texts(values["hard_error_patterns"], "hard_error_patterns"), "hard_error_patterns", re.NOFLAG
        ),
        noise=tuple(
            _pattern([text], "noise_patterns") for text in _texts(values["noise_patterns"], "noise_patterns")
        ),
        blocks=tuple(_block(item) for item in _list(values["blocks"], "blocks")),
    )


def _integer(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"output_digest: `{name}` must be a whole number of at least {minimum}")
    return int(value)


def _directory(value: Any) -> Path | None:
    if not isinstance(value, str):
        raise ConfigError("output_digest: `log_dir` must be a path, or empty for the default")
    return Path(value).expanduser() if value else None


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ConfigError(f"output_digest: `{name}` must be a list")
    return value


def _texts(value: Any, name: str) -> list[str]:
    items = _list(value, name)
    if not all(isinstance(item, str) and item for item in items):
        raise ConfigError(f"output_digest: `{name}` must be a list of non-empty strings")
    return items


def _pattern(sources: list[str], name: str, flags: re.RegexFlag = re.IGNORECASE) -> Pattern[str]:
    joined = "|".join(f"(?:{source})" for source in sources) or _NEVER_MATCHES
    try:
        return re.compile(joined, flags)
    except re.error as error:
        raise ConfigError(f"output_digest: `{name}` holds an invalid regular expression: {error}") from error


def _block(item: Any) -> BlockRule:
    if not isinstance(item, dict) or not isinstance(item.get("start"), str):
        raise ConfigError("output_digest: each entry of `blocks` needs a `start` pattern")
    closing_line = item.get("closing_line", False)
    if not isinstance(closing_line, bool):
        raise ConfigError("output_digest: `closing_line` in `blocks` must be true or false")
    return BlockRule(_pattern([item["start"]], "blocks"), closing_line)

"""Configuration: the shipped defaults, overridden by the user's file. Holds values, decides nothing."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path, home
from astronous.planning.decomposer.areas import normalize_area

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
_PATTERN_KEYS = ("vague_terms", "evidence_terms", "cross_reference_terms", "unverified_terms")
_LIST_KEYS = (
    "broad_areas",
    "surfaces",
    "risk_levels",
    "active_states",
    "locked_states",
    "dependency_line_prefixes",
    *_PATTERN_KEYS,
)


@dataclass(frozen=True)
class Settings:
    max_minutes: int
    max_files: int
    broad_from_areas: int
    broad_from_characters: int
    broad_areas: frozenset[str]
    surfaces: frozenset[str]
    risk_levels: tuple[str, ...]
    active_states: frozenset[str]
    locked_states: frozenset[str]
    vague: re.Pattern[str]
    evidence: re.Pattern[str]
    cross_reference: re.Pattern[str]
    dependency_line: re.Pattern[str]
    unverified: re.Pattern[str]
    queue_file: Path | None
    plans_dir: Path
    registry_file: Path


def build_settings(
    overrides: Mapping[str, Any] | None = None, environ: Mapping[str, str] = os.environ
) -> Settings:
    """Merge `overrides` over the shipped defaults; unset output paths fall under the data directory.

    Raises:
        ConfigError: A key has the wrong type, or a pattern is not a valid regular expression.
    """
    merged = {**_read_defaults(), **(overrides or {})}
    for key in _LIST_KEYS:
        _require_strings(merged, key)
    for key in ("max_minutes", "max_files"):
        _require_positive_int(merged, key)
    for key in ("broad_from_areas", "broad_from_characters"):
        if merged[key] != 0:
            _require_positive_int(merged, key)
    prefixes = "|".join(re.escape(prefix) for prefix in merged["dependency_line_prefixes"]) or r"(?!)"
    return Settings(
        max_minutes=merged["max_minutes"],
        max_files=merged["max_files"],
        broad_from_areas=merged["broad_from_areas"],
        broad_from_characters=merged["broad_from_characters"],
        broad_areas=frozenset(normalize_area(area) for area in merged["broad_areas"]),
        surfaces=frozenset(merged["surfaces"]),
        risk_levels=tuple(merged["risk_levels"]),
        active_states=frozenset(merged["active_states"]),
        locked_states=frozenset(merged["locked_states"]),
        vague=_any_of(merged, "vague_terms"),
        evidence=_any_of(merged, "evidence_terms"),
        cross_reference=_any_of(merged, "cross_reference_terms"),
        dependency_line=re.compile(rf"[ \t]*(?:{prefixes})\b(?P<rest>.*)", re.IGNORECASE),
        unverified=_any_of(merged, "unverified_terms"),
        queue_file=_optional_path(merged, "queue_file"),
        plans_dir=_optional_path(merged, "plans_dir") or home(environ) / "decomposer" / "plans",
        registry_file=_optional_path(merged, "registry_file")
        or home(environ) / "decomposer" / "parents.json",
    )


def load_settings(path: Path | None = None, environ: Mapping[str, str] = os.environ) -> Settings:
    """Read the user's file (`path`, or the module's default location) over the shipped defaults."""
    user_file = path or config_path("decomposer", environ)
    if path is not None and not path.exists():
        raise ConfigError(f"{user_file} does not exist; create it or drop the --config option")
    overrides = read_yaml(user_file, default={})
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, Mapping):
        raise ConfigError(f"{user_file} must be a mapping of settings")
    return build_settings(overrides, environ)


def _read_defaults() -> dict[str, Any]:
    defaults = read_yaml(DEFAULTS_FILE)
    if not isinstance(defaults, dict):
        raise ConfigError(f"{DEFAULTS_FILE} is damaged; reinstall the package")
    return defaults


def _require_strings(values: Mapping[str, Any], key: str) -> None:
    value = values.get(key)
    if not isinstance(value, list) or not all(isinstance(entry, str) for entry in value):
        raise ConfigError(f"setting '{key}' must be a list of strings")


def _require_positive_int(values: Mapping[str, Any], key: str) -> None:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"setting '{key}' must be a whole number of at least 1")


def _any_of(values: Mapping[str, Any], key: str) -> re.Pattern[str]:
    try:
        return re.compile("|".join(f"(?:{entry})" for entry in values[key]) or r"(?!)", re.IGNORECASE)
    except re.error as error:
        raise ConfigError(f"setting '{key}' holds an invalid pattern: {error}") from error


def _optional_path(values: Mapping[str, Any], key: str) -> Path | None:
    value = values.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"setting '{key}' must be a path or null")
    return Path(value).expanduser()

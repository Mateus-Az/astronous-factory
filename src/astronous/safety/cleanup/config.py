"""Reads the cleanup configuration: bundled defaults, then the user's file on top. It validates; it decides nothing."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

BUNDLED_CONFIG = Path(__file__).with_name("defaults.yaml")

Parser = Callable[[Any, str], Any]


@dataclass(frozen=True)
class FactsSettings:
    file: Path
    max_age_minutes: float
    finished_stages: frozenset[str]


@dataclass(frozen=True)
class GitSettings:
    repository: Path | None
    main_refs: tuple[str, ...]
    remote: str
    branch_template: str


@dataclass(frozen=True)
class WorktreeSettings:
    root: Path | None
    protected: tuple[str, ...]
    owner_pattern: Pattern[str]
    remove_unowned: bool


@dataclass(frozen=True)
class CaptureSettings:
    roots: tuple[Path, ...]
    extensions: tuple[str, ...]
    retention_days: float
    keep_merged_batches: int
    keep_markers: tuple[str, ...]
    citation_files: tuple[str, ...]
    free_disk_goal_gb: float


@dataclass(frozen=True)
class ProcessSettings:
    reservations_file: Path
    remote_command: tuple[str, ...]
    protected_commands: Pattern[str]
    owner_grace_seconds: float
    term_wait_seconds: float
    min_age_seconds: float


@dataclass(frozen=True)
class Limits:
    max_items_per_run: int
    max_gb_per_run: float


@dataclass(frozen=True)
class ScheduleSettings:
    """When the running factory cleans by itself. The command has its own `--apply`."""

    every_minutes: float
    apply: bool


@dataclass(frozen=True)
class Config:
    data_dir: Path
    schedule: ScheduleSettings
    facts: FactsSettings
    git: GitSettings
    worktrees: WorktreeSettings
    captures: CaptureSettings
    processes: ProcessSettings
    limits: Limits


def _count(minimum: int) -> Parser:
    def parse(value: Any, name: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ConfigError(f"setting `{name}` must be a whole number of at least {minimum}")
        return int(value)

    return parse


def _number(minimum: float) -> Parser:
    def parse(value: Any, name: str) -> float:
        if isinstance(value, bool) or not isinstance(value, int | float) or not value >= minimum:  # NaN fails
            raise ConfigError(f"setting `{name}` must be a number of at least {minimum}")
        return float(value)

    return parse


def _flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"setting `{name}` must be true or false")
    return value


def _word(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"setting `{name}` must be a non-empty text")
    return value


def _words(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"setting `{name}` must be a list of non-empty texts")
    return tuple(value)


def _pattern(value: Any, name: str) -> Pattern[str]:
    try:
        return re.compile(_word(value, name))
    except re.error as error:
        raise ConfigError(f"setting `{name}` is not a valid regular expression: {error}") from error


def _owner_pattern(value: Any, name: str) -> Pattern[str]:
    pattern = _pattern(value, name)
    if "owner" not in pattern.groupindex:
        raise ConfigError(f"setting `{name}` must have a group called `owner`")
    return pattern


def _extensions(value: Any, name: str) -> tuple[str, ...]:
    words = _words(value, name)
    if not all(word.startswith(".") for word in words):
        raise ConfigError(f"setting `{name}` entries must start with a dot, like `.png`")
    return tuple(word.lower() for word in words)


def _remote_command(value: Any, name: str) -> tuple[str, ...]:
    words = _words(value, name)
    if not any("{machine}" in word for word in words):
        raise ConfigError(f"setting `{name}` must contain `{{machine}}` where the machine name goes")
    return words


def _path(home: Path, *, optional: bool) -> Parser:
    def parse(value: Any, name: str) -> Path | None:
        if value is None and optional:
            return None
        return home / _word(value, name)

    return parse


def _paths(home: Path) -> Parser:
    return lambda value, name: tuple(home / word for word in _words(value, name))


def _schema(home: Path) -> dict[str, dict[str, Parser]]:
    return {
        "schedule": {"every_minutes": _count(1), "apply": _flag},
        "facts": {
            "file": _path(home, optional=False),
            "max_age_minutes": _number(0),
            "finished_stages": lambda value, name: frozenset(_words(value, name)),
        },
        "git": {
            "repository": _path(home, optional=True),
            "main_refs": _words,
            "remote": _word,
            "branch_template": _word,
        },
        "worktrees": {
            "root": _path(home, optional=True),
            "protected": _words,
            "owner_pattern": _owner_pattern,
            "remove_unowned": _flag,
        },
        "captures": {
            "roots": _paths(home),
            "extensions": _extensions,
            "retention_days": _number(0),
            "keep_merged_batches": _count(0),
            "keep_markers": _words,
            "citation_files": _words,
            "free_disk_goal_gb": _number(0),
        },
        "processes": {
            "reservations_file": _path(home, optional=False),
            "remote_command": _remote_command,
            "protected_commands": _pattern,
            "owner_grace_seconds": _number(0),
            "term_wait_seconds": _number(0),
            "min_age_seconds": _number(0),
        },
        "limits": {"max_items_per_run": _count(1), "max_gb_per_run": _number(0)},
    }


def _parse_section(name: str, raw: object, parsers: Mapping[str, Parser]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ConfigError(f"setting `{name}` must be a mapping")
    unknown = sorted(set(raw) - set(parsers))
    if unknown:
        raise ConfigError(f"unknown key(s) {unknown} in `{name}`; allowed: {sorted(parsers)}")
    return {key: parse(raw[key], f"{name}.{key}") for key, parse in parsers.items()}


def parse_config(merged: Mapping[str, Any], home: Path) -> Config:
    """Validate a complete mapping.

    Raises:
        ConfigError: A section or key is unknown, missing or has the wrong type, or a pattern does not compile.
    """
    schema = _schema(home)
    unknown = sorted(set(merged) - set(schema))
    if unknown:
        raise ConfigError(f"unknown section(s) {unknown}; allowed: {sorted(schema)}")
    parts = {name: _parse_section(name, merged.get(name), parsers) for name, parsers in schema.items()}
    return Config(
        data_dir=home / "cleanup",
        schedule=ScheduleSettings(**parts["schedule"]),
        facts=FactsSettings(**parts["facts"]),
        git=GitSettings(**parts["git"]),
        worktrees=WorktreeSettings(**parts["worktrees"]),
        captures=CaptureSettings(**parts["captures"]),
        processes=ProcessSettings(**parts["processes"]),
        limits=Limits(**parts["limits"]),
    )


def load_config(home: Path, user_file: Path | None = None) -> Config:
    """Return the bundled defaults with the keys of `user_file` laid over them, section by section.

    Raises:
        ConfigError: The user's file is not a mapping, or any value is invalid.
    """
    user = (read_yaml(user_file, {}) if user_file else {}) or {}
    if not isinstance(user, Mapping):
        raise ConfigError(f"{user_file} must hold a mapping of cleanup settings")
    return build_config(user, home)


def build_config(overrides: Mapping[str, Any], home: Path) -> Config:
    """Return the bundled defaults with `overrides` laid over them, section by section.

    Raises:
        ConfigError: A section, a key or a value is invalid.
    """
    merged: dict[str, Any] = {name: dict(section) for name, section in read_yaml(BUNDLED_CONFIG, {}).items()}
    for name, section in overrides.items():
        if not isinstance(section, Mapping) or name not in merged:
            raise ConfigError(f"setting `{name}` is not a section; sections are {sorted(merged)}")
        merged[name].update(section)
    return parse_config(merged, home)

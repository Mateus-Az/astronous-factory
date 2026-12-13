"""Options: the bundled defaults, overridden key by key by the user's file. An unknown option is an error."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")
_TOP_LEVEL = {"max_rule_chars", "search", "audit", "causes"}


@dataclass(frozen=True)
class Weights:
    file: int
    environment: int
    topic: int
    text: int


@dataclass(frozen=True)
class SearchSettings:
    limit: int
    max_chars: int
    weights: Weights


@dataclass(frozen=True)
class AuditSettings:
    obsolete_after_days: int
    stalled_after_days: int
    triage_above: int
    ineffective_after: int


@dataclass(frozen=True)
class Cause:
    """A kind of failure `extract` knows: the text that reveals it and the rule it proposes."""

    name: str
    pattern: str
    rule: str
    per_target: bool = False


@dataclass(frozen=True)
class Settings:
    max_rule_chars: int
    search: SearchSettings
    audit: AuditSettings
    causes: tuple[Cause, ...]


def load_settings(user_file: Path | None = None) -> Settings:
    """Read the defaults and apply the user's file over them.

    Raises:
        ConfigError: The file has an unknown option, a bad pattern, or a rule longer than `max_rule_chars`.
    """
    user = (read_yaml(user_file, {}) if user_file else {}) or {}
    merged = _merge(read_yaml(DEFAULTS_PATH), user)
    unknown = set(merged) - _TOP_LEVEL
    if unknown:
        raise ConfigError(f"unknown lessons option(s) {sorted(unknown)}; allowed: {sorted(_TOP_LEVEL)}")
    try:
        settings = _build(merged)
    except TypeError as error:
        raise ConfigError(
            f"lessons configuration is malformed: {error}; compare it with defaults.yaml"
        ) from error
    _check_causes(settings)
    return settings


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        both_mappings = isinstance(value, dict) and isinstance(result.get(key), dict)
        result[key] = _merge(result[key], value) if both_mappings else value
    return result


def _build(merged: dict[str, Any]) -> Settings:
    search = dict(merged["search"])
    weights = Weights(**search.pop("weights"))
    return Settings(
        max_rule_chars=merged["max_rule_chars"],
        search=SearchSettings(weights=weights, **search),
        audit=AuditSettings(**merged["audit"]),
        causes=tuple(Cause(**cause) for cause in merged["causes"]),
    )


def _check_causes(settings: Settings) -> None:
    for cause in settings.causes:
        try:
            re.compile(cause.pattern)
        except re.error as error:
            raise ConfigError(f"cause {cause.name}: pattern is not a regular expression ({error})") from error
        if len(cause.rule) > settings.max_rule_chars:
            raise ConfigError(f"cause {cause.name}: rule is longer than {settings.max_rule_chars} characters")

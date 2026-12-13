"""Configuration: the shipped defaults, overridden by the user's file. Holds values, decides nothing."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path
from astronous.quality.roles.vocabulary import RISKS

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
_NAMED_GROUPS = ("advisers", "reviewers")


@dataclass(frozen=True)
class ReviewerRule:
    files: tuple[str, ...]
    ignored: tuple[str, ...]
    risks: tuple[str, ...]


@dataclass(frozen=True)
class SecondOpinionRule:
    role: str
    risks: tuple[str, ...]
    areas: tuple[str, ...]
    changed_lines: int


@dataclass(frozen=True)
class Settings:
    settle_reviews: bool
    """Whether a worker believes a reviewer only after this module checked its findings."""
    person_after: int
    near_lines: int
    similar_words: float
    min_quote_chars: int
    max_findings: int
    max_file_bytes: int
    run_timeout_s: float
    total_timeout_s: float
    output_tail_bytes: int
    environment: tuple[str, ...]
    keep_days: int
    advisers: Mapping[str, tuple[str, ...]]
    adviser_timeout_s: float
    confirm_quotes: bool
    second_opinion: SecondOpinionRule
    reviewers: Mapping[str, ReviewerRule]


def load_settings(path: Path | None = None, environ: Mapping[str, str] = os.environ) -> Settings:
    """Read `path`, or the user's `findings.yaml`, over the defaults.

    Raises:
        ConfigError: The named file is missing, a key is unknown, or a value has the wrong type.
    """
    if path is not None and not path.is_file():
        raise ConfigError(f"{path} does not exist; check --config")
    overrides = read_yaml(path or config_path("findings", environ)) or {}
    return build_settings(_mapping(overrides, "the findings configuration"))


def build_settings(overrides: Mapping[str, Any] | None = None) -> Settings:
    """Merge `overrides` over the shipped defaults; an adviser or reviewer set to null is removed."""
    values = _merge(read_yaml(DEFAULTS_FILE), overrides or {})
    second, reviewers = values["second_opinion"], values["reviewers"]
    return Settings(
        settle_reviews=_flag(values, "settle_reviews"),
        person_after=_whole(values, "person_after", 1),
        near_lines=_whole(values, "near_lines", 0),
        similar_words=_number(values, "similar_words"),
        min_quote_chars=_whole(values, "min_quote_chars", 1),
        max_findings=_whole(values, "max_findings", 1),
        max_file_bytes=_whole(values, "max_file_bytes", 1),
        run_timeout_s=_number(values, "run_timeout_s"),
        total_timeout_s=_number(values, "total_timeout_s"),
        output_tail_bytes=_whole(values, "output_tail_bytes", 1),
        environment=_texts(values, "environment"),
        keep_days=_whole(values, "keep_days", 1),
        advisers={name: _texts(values["advisers"], name) for name in values["advisers"]},
        adviser_timeout_s=_number(values, "adviser_timeout_s"),
        confirm_quotes=_flag(values, "confirm_quotes"),
        second_opinion=SecondOpinionRule(
            role=str(second["role"]),
            risks=_risks(second),
            areas=_texts(second, "areas"),
            changed_lines=_whole(second, "changed_lines", 1),
        ),
        reviewers={name: _reviewer(name, reviewers[name]) for name in sorted(reviewers)},
    )


def _merge(defaults: dict[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    _refuse_unknown(overrides, defaults, "findings")
    merged = defaults | dict(overrides)
    merged["second_opinion"] = _section(defaults["second_opinion"], overrides.get("second_opinion", {}))
    for group in _NAMED_GROUPS:
        entries = {**defaults[group], **_mapping(overrides.get(group, {}), group)}
        merged[group] = {str(name): entry for name, entry in entries.items() if entry is not None}
    return merged


def _section(defaults: dict[str, Any], given: Any) -> dict[str, Any]:
    given = _mapping(given, "second_opinion")
    _refuse_unknown(given, defaults, "second_opinion")
    return defaults | dict(given)


def _reviewer(name: str, entry: Any) -> ReviewerRule:
    defaults: dict[str, Any] = {"files": [], "except": [], "risks": []}
    given = _mapping(entry, f"reviewers.{name}")
    _refuse_unknown(given, defaults, f"reviewers.{name}")
    values = defaults | dict(given)
    return ReviewerRule(_texts(values, "files"), _texts(values, "except"), _risks(values))


def _refuse_unknown(given: Mapping[str, Any], known: Mapping[str, Any], where: str) -> None:
    unknown = sorted(str(key) for key in set(given) - set(known))
    if unknown:
        raise ConfigError(f"{where}: unknown key {', '.join(unknown)}; use {', '.join(sorted(known))}")


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} must be a mapping of names to values")
    return value


def _texts(values: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = values[key]
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"findings: {key} must be a list of texts")
    return tuple(value)


def _risks(values: Mapping[str, Any]) -> tuple[str, ...]:
    risks = _texts(values, "risks")
    if set(risks) - set(RISKS):
        raise ConfigError(f"findings: risks must be among {', '.join(RISKS)}")
    return risks


def _whole(values: Mapping[str, Any], key: str, minimum: int) -> int:
    value = values[key]
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ConfigError(f"findings: {key} must be a whole number of at least {minimum}")
    return value


def _number(values: Mapping[str, Any], key: str) -> float:
    value = values[key]
    if not isinstance(value, int | float) or isinstance(value, bool) or not 0 < value < float("inf"):
        raise ConfigError(f"findings: {key} must be a number above zero")
    return float(value)


def _flag(values: Mapping[str, Any], key: str) -> bool:
    value = values[key]
    if not isinstance(value, bool):
        raise ConfigError(f"findings: {key} must be true or false")
    return value

"""Configuration: the shipped defaults, overridden by the user's file. Holds values, decides nothing."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path
from astronous.quality.collision.model import SEVERITIES

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
BLOCK_STYLES = ("braces", "indent")


@dataclass(frozen=True)
class Language:
    suffixes: frozenset[str]
    blocks: str
    line_comment: str


@dataclass(frozen=True)
class AppendOnly:
    """Files where branches only add entries, and the pattern that names an entry."""

    files: tuple[str, ...]
    entry: re.Pattern[str]


@dataclass(frozen=True)
class Words:
    """Vocabulary used to read a block header."""

    control: frozenset[str]
    declaration: frozenset[str]
    container: frozenset[str]
    attribute: frozenset[str]


@dataclass(frozen=True)
class SymbolRules:
    """What is shared state, and what switches it off."""

    reserved: frozenset[str]
    ignored: re.Pattern[str]
    ignored_namespaces: frozenset[str]
    zero: str
    reset_methods: frozenset[str]
    fill_functions: frozenset[str]


@dataclass(frozen=True)
class Settings:
    base_refs: tuple[str, ...]
    compare_with_base: bool
    include_uncommitted: bool
    minimum_severity: str
    notice_severity: str
    near_lines: int
    conflict_lines: int
    max_file_bytes: int
    max_line_length: int
    git_timeout_seconds: int
    append_only: tuple[AppendOnly, ...]
    languages: tuple[Language, ...]
    words: Words
    symbols: SymbolRules

    def language_of(self, path: str) -> Language | None:
        suffix = PurePosixPath(path).suffix.lower()
        return next((language for language in self.languages if suffix in language.suffixes), None)

    def append_only_rule(self, path: str) -> AppendOnly | None:
        name = PurePosixPath(path).name
        return next(
            (rule for rule in self.append_only if any(fnmatch(name, pattern) for pattern in rule.files)), None
        )


def build_settings(overrides: Mapping[str, Any] | None = None) -> Settings:
    """Merge `overrides` over the shipped defaults.

    Raises:
        ConfigError: A key is unknown, has the wrong type, or holds an invalid pattern.
    """
    defaults = read_yaml(DEFAULTS_FILE)
    if unknown := sorted(set(overrides or {}) - set(defaults)):
        raise ConfigError(
            f"unknown collision setting: {', '.join(unknown)}; valid keys are in {DEFAULTS_FILE}"
        )
    values = {**defaults, **(overrides or {})}
    return Settings(
        base_refs=_strings(values, "base_refs"),
        compare_with_base=_boolean(values, "compare_with_base"),
        include_uncommitted=_boolean(values, "include_uncommitted"),
        minimum_severity=_severity(values, "minimum_severity"),
        notice_severity=_severity(values, "notice_severity"),
        near_lines=_count(values, "near_lines"),
        conflict_lines=_count(values, "conflict_lines"),
        max_file_bytes=_count(values, "max_file_bytes"),
        max_line_length=_count(values, "max_line_length"),
        git_timeout_seconds=_count(values, "git_timeout_seconds"),
        append_only=tuple(_append_only(item) for item in _mappings(values, "append_only")),
        languages=tuple(_language(item) for item in _mappings(values, "languages")),
        words=Words(
            control=_words(values, "control_words"),
            declaration=_words(values, "declaration_words"),
            container=_words(values, "container_words"),
            attribute=_words(values, "attribute_words"),
        ),
        symbols=_symbol_rules(values),
    )


def load_settings(path: Path | None = None, environ: Mapping[str, str] = os.environ) -> Settings:
    """Read the user's file (`path`, or the module's default location) over the shipped defaults."""
    if path is not None and not path.is_file():
        raise ConfigError(f"{path} does not exist; create it or drop the --config option")
    user_file = path or config_path("collision", environ)
    overrides = read_yaml(user_file) or {}
    if not isinstance(overrides, Mapping):
        raise ConfigError(f"{user_file} must be a mapping of settings")
    return build_settings(overrides)


def _symbol_rules(values: Mapping[str, Any]) -> SymbolRules:
    zero = "|".join(f"(?:{value})" for value in _strings(values, "zero_values"))
    _pattern(zero, "zero_values")
    return SymbolRules(
        reserved=_words(values, "reserved_words"),
        ignored=_pattern(values["ignored_symbols"], "ignored_symbols"),
        ignored_namespaces=_words(values, "ignored_namespaces"),
        zero=f"(?:{zero})",
        reset_methods=_words(values, "reset_methods"),
        fill_functions=_words(values, "fill_functions"),
    )


def _append_only(item: Mapping[str, Any]) -> AppendOnly:
    entry = _pattern(item.get("entry"), "append_only.entry")
    if not entry.groups:
        raise ConfigError("'append_only.entry' needs a group that captures the name of the entry")
    return AppendOnly(_strings(item, "files"), entry)


def _language(item: Mapping[str, Any]) -> Language:
    if item.get("blocks") not in BLOCK_STYLES:
        raise ConfigError(f"'languages.blocks' must be one of {', '.join(BLOCK_STYLES)}")
    comment = item.get("line_comment")
    if not isinstance(comment, str) or not comment:
        raise ConfigError("'languages.line_comment' must be a non-empty string")
    return Language(_words(item, "suffixes"), item["blocks"], comment)


def _pattern(value: Any, key: str) -> re.Pattern[str]:
    if not isinstance(value, str):
        raise ConfigError(f"'{key}' must be a regular expression")
    try:
        return re.compile(value)
    except re.error as error:
        raise ConfigError(f"'{key}' is not a valid regular expression: {error}") from error


def _words(values: Mapping[str, Any], key: str) -> frozenset[str]:
    value = values.get(key)
    if not isinstance(value, str):
        raise ConfigError(f"'{key}' must be one string of words separated by spaces")
    return frozenset(value.split())


def _strings(values: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = values.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(entry, str) for entry in value):
        raise ConfigError(f"'{key}' must be a non-empty list of strings")
    return tuple(value)


def _mappings(values: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    value = values.get(key)
    if not isinstance(value, list) or not all(isinstance(entry, Mapping) for entry in value):
        raise ConfigError(f"'{key}' must be a list of mappings")
    return value


def _severity(values: Mapping[str, Any], key: str) -> str:
    value = values.get(key)
    if value not in SEVERITIES:
        raise ConfigError(f"'{key}' must be one of {', '.join(SEVERITIES)}")
    return str(value)


def _boolean(values: Mapping[str, Any], key: str) -> bool:
    value = values.get(key)
    if not isinstance(value, bool):
        raise ConfigError(f"'{key}' must be true or false")
    return value


def _count(values: Mapping[str, Any], key: str) -> int:
    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"'{key}' must be a whole number, zero or more")
    return value

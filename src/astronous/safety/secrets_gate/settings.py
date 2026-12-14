"""Settings of the secrets gate: packaged defaults plus the user's overrides. Reads files; decides nothing."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.safety.secrets_gate.checks import CHECK_NAMES, CheckPolicy

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")
SENSITIVE_FILE_CATEGORY = "sensitive_file"
BYTES_PER_MB = 2**20
NUMBER_KEYS = (
    "max_file_mb",
    "binary_probe_bytes",
    "waiver_max_days",
    "min_literal_length",
    "min_literal_length_in_logs",
)
TEXT_LIST_KEYS = (
    "skip_directories",
    "sensitive_file_patterns",
    "template_file_patterns",
    "reserved_email_domains",
    "reserved_email_suffixes",
    "automated_email_names",
)


@dataclass(frozen=True)
class RuleSpec:
    """One detection rule, as written in the configuration."""

    name: str
    category: str
    pattern: str
    group: int
    check: str
    needs: tuple[str, ...]
    mask_only: bool
    continues: str = ""
    """Pattern of the lines after a match that carry the rest of the value; empty for a value of one line."""


@dataclass(frozen=True)
class NamePolicy:
    """Which file names must never be versioned."""

    sensitive: tuple[re.Pattern[str], ...]
    templates: tuple[re.Pattern[str], ...]
    backup_suffix: re.Pattern[str]


@dataclass(frozen=True)
class Settings:
    base_ref: str
    max_file_bytes: int
    binary_probe_bytes: int
    waiver_max_days: int
    min_literal_length: int
    min_literal_length_in_logs: int
    skip_directories: frozenset[str]
    names: NamePolicy
    checks: CheckPolicy
    actions: Mapping[str, str]
    rules: tuple[RuleSpec, ...]


def load_settings(user_path: Path | None = None) -> Settings:
    """Merge the user's file over the packaged defaults.

    Raises:
        ConfigError: A key is unknown, a value is invalid, or a file is not valid YAML. The message names the file.
    """
    defaults = dict(read_yaml(DEFAULTS_PATH, {}))
    user = (read_yaml(user_path, {}) if user_path else {}) or {}
    if not isinstance(user, dict):
        raise ConfigError(f"{user_path} must be a mapping of settings; see the packaged defaults.yaml")
    try:
        return _overlay(defaults, user)
    except (ConfigError, TypeError, ValueError, OverflowError) as error:
        raise ConfigError(f"{user_path}: {error}") from error


def _overlay(defaults: Mapping[str, Any], user: Mapping[str, Any]) -> Settings:
    unknown = sorted(set(user) - set(defaults) - {"disabled_rules"})
    if unknown:
        raise ConfigError(f"unknown key(s) {unknown}; valid keys are {sorted(defaults)}")
    merged = {**defaults, **user}
    for rule in _mappings(user, "rules"):
        _require_rule_keys(rule)
    merged["rules"] = _merge_rules(
        defaults["rules"], user.get("rules") or [], user.get("disabled_rules") or []
    )
    return _build(merged)


def _merge_rules(
    defaults: Sequence[Mapping[str, Any]], extra: Sequence[Mapping[str, Any]], disabled: Sequence[str]
) -> list[Mapping[str, Any]]:
    known = {rule["name"] for rule in defaults}
    unknown = sorted(set(disabled) - known)
    if unknown:
        raise ConfigError(f"secrets_gate: disabled_rules names no packaged rule: {unknown}")
    replaced = {rule["name"]: rule for rule in extra}
    kept = [replaced.pop(rule["name"], rule) for rule in defaults if rule["name"] not in disabled]
    return kept + list(replaced.values())


def _build(values: Mapping[str, Any]) -> Settings:
    for key in TEXT_LIST_KEYS:
        _require_texts(values[key], key)
    if not isinstance(values["actions"], Mapping):
        raise ConfigError("secrets_gate: actions must map a category to what to do")
    actions = dict(values["actions"])
    rules = tuple(_rule_spec(raw, actions) for raw in values["rules"])
    names = [rule.name for rule in rules]
    if len(set(names)) != len(names):
        raise ConfigError("secrets_gate: rule names must be unique")
    for key in NUMBER_KEYS:
        _require_positive(values, key)
    if SENSITIVE_FILE_CATEGORY not in actions:
        raise ConfigError(f"secrets_gate: actions needs an entry for {SENSITIVE_FILE_CATEGORY!r}")
    return Settings(
        base_ref=str(values["base_ref"]),
        max_file_bytes=int(values["max_file_mb"] * BYTES_PER_MB),
        binary_probe_bytes=values["binary_probe_bytes"],
        waiver_max_days=values["waiver_max_days"],
        min_literal_length=values["min_literal_length"],
        min_literal_length_in_logs=values["min_literal_length_in_logs"],
        skip_directories=frozenset(values["skip_directories"]),
        names=NamePolicy(
            sensitive=_patterns(values["sensitive_file_patterns"], "sensitive_file_patterns"),
            templates=_patterns(values["template_file_patterns"], "template_file_patterns"),
            backup_suffix=_pattern(values["backup_suffix_pattern"], "backup_suffix_pattern", re.IGNORECASE),
        ),
        checks=CheckPolicy(
            placeholder=_pattern(values["placeholder_pattern"], "placeholder_pattern", re.IGNORECASE),
            environment_read=_pattern(values["environment_read_pattern"], "environment_read_pattern"),
            environment_reference=_pattern(
                values["environment_reference_pattern"], "environment_reference_pattern"
            ),
            reserved_email_domains=frozenset(values["reserved_email_domains"]),
            reserved_email_suffixes=tuple(values["reserved_email_suffixes"]),
            automated_email_names=frozenset(values["automated_email_names"]),
        ),
        actions=actions,
        rules=rules,
    )


def _require_rule_keys(raw: Mapping[str, Any]) -> None:
    missing = [key for key in ("name", "category", "pattern") if key not in raw]
    if missing:
        raise ConfigError(f"secrets_gate: a rule is missing {missing}: {dict(raw)}")


def _rule_spec(raw: Mapping[str, Any], actions: Mapping[str, str]) -> RuleSpec:
    name = str(raw["name"])
    group = raw.get("group", 0)
    if isinstance(group, bool) or not isinstance(group, int) or group < 0:
        raise ConfigError(f"secrets_gate: rule {name!r} needs a whole number in `group`, got {group!r}")
    _require_texts(raw.get("needs", []), f"needs of rule {name!r}")
    spec = RuleSpec(
        name=name,
        category=str(raw["category"]),
        pattern=str(raw["pattern"]),
        group=group,
        check=str(raw.get("check", "")),
        needs=tuple(str(word).lower() for word in raw.get("needs", ())),
        mask_only=bool(raw.get("mask_only", False)),
        continues=str(raw.get("continues", "")),
    )
    if spec.check and spec.check not in CHECK_NAMES:
        raise ConfigError(
            f"secrets_gate: rule {spec.name!r} uses unknown check {spec.check!r}; use one of {CHECK_NAMES}"
        )
    if spec.category not in actions:
        raise ConfigError(
            f"secrets_gate: rule {spec.name!r} has category {spec.category!r} with no entry in actions"
        )
    _pattern(spec.continues, f"continues of rule {spec.name!r}")
    compiled = _pattern(spec.pattern, f"rule {spec.name!r}")
    if spec.group > compiled.groups:
        raise ConfigError(
            f"secrets_gate: rule {spec.name!r} uses group {spec.group} but the pattern has {compiled.groups}"
        )
    return spec


def _pattern(text: str, where: str, flags: int = 0) -> re.Pattern[str]:
    try:
        return re.compile(text, flags)
    except re.error as error:
        raise ConfigError(f"secrets_gate: {where} is not a valid regular expression: {error}") from error


def _patterns(texts: Sequence[str], where: str) -> tuple[re.Pattern[str], ...]:
    return tuple(_pattern(text, where, re.IGNORECASE) for text in texts)


def _mappings(values: Mapping[str, Any], key: str) -> list[Mapping[str, Any]]:
    found = values.get(key) or []
    if not isinstance(found, list) or not all(isinstance(item, Mapping) for item in found):
        raise ConfigError(f"secrets_gate: {key} must be a list of mappings")
    return found


def _require_texts(value: Any, where: str) -> None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"secrets_gate: {where} must be a list of text, got {value!r}")


def _require_positive(values: Mapping[str, Any], key: str) -> None:
    value = values[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not value > 0:  # NaN fails
        raise ConfigError(f"secrets_gate: {key} must be a positive number, got {value!r}")

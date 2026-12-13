"""Messaging settings: packaged defaults plus the user's overrides. Reads files; decides nothing."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.knowledge.messaging.model import MessageError, validate_name

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")


@dataclass(frozen=True)
class PriorityRule:
    ttl_minutes: float
    requires_confirmation: bool


@dataclass(frozen=True)
class Settings:
    broadcast: str
    escalation_recipient: str
    trusted_senders: frozenset[str]
    max_text_bytes: int
    max_data_bytes: int
    max_note_chars: int
    max_subject_chars: int
    max_open_per_inbox: int
    kinds: tuple[str, ...]
    default_kind: str
    priorities: Mapping[str, PriorityRule]

    @property
    def default_priority(self) -> str:
        return next(iter(self.priorities))

    def rank(self, priority: str) -> int:
        """Return the position of a priority; a higher rank may take the queue slot of a lower one."""
        return list(self.priorities).index(priority)


def load_settings(user_path: Path | None = None) -> Settings:
    """Merge the user's file over the packaged defaults.

    Raises:
        ConfigError: A key is unknown, a value is invalid, or a file is not valid YAML.
    """
    merged = dict(read_yaml(DEFAULTS_PATH, {}))
    user = (read_yaml(user_path, {}) if user_path else {}) or {}
    unknown = sorted(set(user) - set(merged))
    if unknown:
        raise ConfigError(f"{user_path}: unknown key(s) {unknown}; valid keys are {sorted(merged)}")
    merged.update(user)
    return _build(merged)


def _build(values: Mapping[str, Any]) -> Settings:
    priorities = {name: _priority_rule(name, raw) for name, raw in dict(values["priorities"]).items()}
    kinds = tuple(values["kinds"])
    if not priorities:
        raise ConfigError("messaging: priorities must list at least one entry")
    if values["default_kind"] not in kinds:
        raise ConfigError(f"messaging: default_kind {values['default_kind']!r} is not in kinds {list(kinds)}")
    for key in ("broadcast", "escalation_recipient"):
        try:
            validate_name(str(values[key]), key)
        except MessageError as error:
            raise ConfigError(f"messaging: {error}") from error
    for key in (
        "max_text_bytes",
        "max_data_bytes",
        "max_note_chars",
        "max_subject_chars",
        "max_open_per_inbox",
    ):
        if isinstance(values[key], bool) or not isinstance(values[key], int) or values[key] < 1:
            raise ConfigError(f"messaging: {key} must be a positive integer, got {values[key]!r}")
    return Settings(
        broadcast=values["broadcast"],
        escalation_recipient=values["escalation_recipient"],
        trusted_senders=frozenset(values["trusted_senders"]),
        max_text_bytes=values["max_text_bytes"],
        max_data_bytes=values["max_data_bytes"],
        max_note_chars=values["max_note_chars"],
        max_subject_chars=values["max_subject_chars"],
        max_open_per_inbox=values["max_open_per_inbox"],
        kinds=kinds,
        default_kind=values["default_kind"],
        priorities=priorities,
    )


def _priority_rule(name: str, raw: Mapping[str, Any]) -> PriorityRule:
    ttl = raw.get("ttl_minutes")
    if isinstance(ttl, bool) or not isinstance(ttl, int | float) or not math.isfinite(ttl) or ttl <= 0:
        raise ConfigError(f"messaging: priority {name!r} needs a positive ttl_minutes, got {ttl!r}")
    return PriorityRule(float(ttl), bool(raw.get("requires_confirmation", False)))

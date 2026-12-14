"""Configuration: the shipped defaults, overridden by the user's file. Holds values, decides nothing."""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
_TEXT_KEYS = (
    "tasks_file",
    "messages_dir",
    "lessons_file",
    "workspace",
    "notes_dir",
    "output_dir",
    "notes_file",
    "requests_file",
    "contract_file",
    "delivery_file",
    "blocked_file",
    "findings_glob",
    "gate_glob",
)
_LIST_KEYS = (
    "rules_files",
    "delivery_sections",
    "base_refs",
    "active_states",
    "trusted_senders",
    "denied_paths",
)
_COUNT_KEYS = ("bytes_per_token", "min_budget_bytes", "delivery_excerpt_bytes", "max_read_bytes")


@dataclass(frozen=True)
class Settings:
    budget_bytes: int
    budget_tokens: int | None
    bytes_per_token: int
    min_budget_bytes: int
    reserve_ratio: float
    tasks_file: str
    messages_dir: str
    lessons_file: str
    workspace: str
    notes_dir: str
    output_dir: str
    rules_files: tuple[str, ...]
    notes_file: str
    requests_file: str
    contract_file: str
    delivery_file: str
    blocked_file: str
    findings_glob: str
    gate_glob: str
    delivery_sections: tuple[str, ...]
    delivery_excerpt_bytes: int
    max_read_bytes: int
    base_refs: tuple[str, ...]
    active_states: tuple[str, ...]
    trusted_senders: tuple[str, ...]
    denied_paths: tuple[str, ...]
    neutralize_slash: bool
    mask_paths: bool

    def resolve(self, template: str, home: Path, task_id: str) -> Path:
        """Fill `{home}` and `{id}` in a path template.

        Raises:
            ConfigError: The template uses a placeholder that does not exist.
        """
        try:
            return Path(template.format(home=home, id=task_id))
        except (KeyError, IndexError, ValueError) as error:
            raise ConfigError(
                f"path template {template!r} is invalid ({error}); use only {{home}} and {{id}}"
            ) from error


def build_settings(overrides: Mapping[str, Any] | None = None) -> Settings:
    """Merge `overrides` over the shipped defaults.

    Raises:
        ConfigError: A key is unknown or has the wrong type, or a number is out of range.
    """
    merged = {**read_yaml(DEFAULTS_FILE, {}), **(overrides or {})}
    unknown = sorted(set(merged) - {field.name for field in fields(Settings)})
    if unknown:
        raise ConfigError(
            f"unknown context_pack setting(s): {', '.join(unknown)}; see docs/modules/context_pack.md"
        )
    for key in _TEXT_KEYS:
        _require(isinstance(merged[key], str) and merged[key], key, "a non-empty string")
    for key in _LIST_KEYS:
        _require(_is_string_list(merged[key]), key, "a list of strings")
    for key in ("budget_bytes", *_COUNT_KEYS):
        _require(_is_count(merged[key]), key, "a positive integer")
    _require(
        merged["budget_tokens"] is None or _is_count(merged["budget_tokens"]),
        "budget_tokens",
        "empty or a positive integer",
    )
    _require(_is_ratio(merged["reserve_ratio"]), "reserve_ratio", "a number between 0 and 0.25")
    for key in ("neutralize_slash", "mask_paths"):
        _require(isinstance(merged[key], bool), key, "true or false")
    values: dict[str, Any] = {
        key: tuple(value) if isinstance(value, list) else value for key, value in merged.items()
    }
    return Settings(**values)


def load_settings(config_file: Path) -> Settings:
    """Read the user's configuration file, if it exists, over the shipped defaults."""
    return build_settings(read_yaml(config_file, {}) or {})


def _require(condition: bool, key: str, expected: str) -> None:
    if not condition:
        raise ConfigError(f"context_pack setting {key!r} must be {expected}")


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_ratio(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and 0 < value <= 0.25


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)

"""The guard policy: shipped defaults, overridden by the user's file. Holds values, decides nothing."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path
from astronous.safety.guard.model import PRECEDENCE, RULE_PROCESS, RULE_RESOURCE

DEFAULTS_FILE = Path(__file__).with_name("defaults.yaml")
_COMMAND_RULES = (RULE_PROCESS, RULE_RESOURCE)
_ACTIONS_OF_TOOLS = ("command", "read", "write", "search")
_LIST_KEYS = (
    "observe_rules",
    "read_only_roles",
    "protected_branches",
    "protected_worktrees",
    "forbidden_locks",
    "blocked_credentials",
    "allowed_templates",
    "protected_paths",
    "log_command_record_types",
)


@dataclass(frozen=True)
class BlockedCommand:
    command: str
    rule: str
    reason: str
    arguments: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolBinding:
    """Which event action a tool call becomes, and which input key holds its command or path."""

    action: str
    field: str


@dataclass(frozen=True)
class Keys:
    """Names of the keys that carry a tool call inside a JSON record."""

    tool: str
    input: str
    directory: str = ""


@dataclass(frozen=True)
class Policy:
    enabled: bool
    log_denials: bool
    observe_rules: frozenset[str]
    read_only_roles: frozenset[str]
    protected_branches: frozenset[str]
    protected_worktrees: tuple[str, ...]
    forbidden_locks: tuple[str, ...]
    blocked_commands: tuple[BlockedCommand, ...]
    blocked_credentials: tuple[str, ...]
    allowed_templates: tuple[str, ...]
    protected_paths: tuple[str, ...]
    insistence_count: int
    insistence_window_seconds: int
    alternatives: Mapping[str, str]
    tool_map: Mapping[str, ToolBinding]
    hook_keys: Keys
    log_keys: Keys
    log_command_record_types: frozenset[str]


def build_policy(overrides: Mapping[str, Any] | None = None) -> Policy:
    """Merge `overrides` over the shipped defaults.

    Raises:
        ConfigError: A key is unknown or has the wrong type, or a rule name does not exist.
    """
    defaults = _read_defaults()
    overrides = dict(overrides or {})
    unknown = sorted(set(overrides) - set(defaults))
    if unknown:
        raise ConfigError(f"unknown guard setting(s): {', '.join(unknown)}; see the shipped defaults.yaml")
    merged = {**defaults, **overrides}
    for key in ("alternatives", "tool_map"):
        merged[key] = {**defaults[key], **(overrides.get(key) or {})}
    for key in _LIST_KEYS:
        _require_strings(merged, key)
    unknown_rules = sorted(set(merged["observe_rules"]) - set(PRECEDENCE))
    if unknown_rules:
        raise ConfigError(
            f"observe_rules names unknown rule(s) {unknown_rules}; rules are {list(PRECEDENCE)}"
        )
    return Policy(
        enabled=_require_bool(merged, "enabled"),
        log_denials=_require_bool(merged, "log_denials"),
        observe_rules=frozenset(merged["observe_rules"]),
        read_only_roles=frozenset(merged["read_only_roles"]),
        protected_branches=frozenset(merged["protected_branches"]),
        protected_worktrees=tuple(merged["protected_worktrees"]),
        forbidden_locks=tuple(merged["forbidden_locks"]),
        blocked_commands=_blocked_commands(merged.get("blocked_commands")),
        blocked_credentials=tuple(merged["blocked_credentials"]),
        allowed_templates=tuple(merged["allowed_templates"]),
        protected_paths=tuple(merged["protected_paths"]),
        insistence_count=_require_positive_int(merged, "insistence_count"),
        insistence_window_seconds=_require_positive_int(merged, "insistence_window_seconds"),
        alternatives=_alternatives(merged["alternatives"]),
        tool_map=_tool_map(merged["tool_map"]),
        hook_keys=_keys(merged, "hook_keys"),
        log_keys=_keys(merged, "log_keys"),
        log_command_record_types=frozenset(merged["log_command_record_types"]),
    )


def load_policy(environ: Mapping[str, str] = os.environ) -> Policy:
    """Read the user's `guard.yaml` from the configuration directory, if any, over the defaults."""
    user = read_yaml(config_path("guard", environ), {})
    if not isinstance(user, dict):
        raise ConfigError("guard.yaml must be a mapping of settings; see the shipped defaults.yaml")
    return build_policy(user)


def _read_defaults() -> dict[str, Any]:
    data = read_yaml(DEFAULTS_FILE)
    if not isinstance(data, dict):
        raise ConfigError(f"{DEFAULTS_FILE} is damaged; reinstall the package")
    return data


def _blocked_commands(raw: object) -> tuple[BlockedCommand, ...]:
    if not isinstance(raw, list):
        raise ConfigError("blocked_commands must be a list")
    return tuple(_blocked_command(entry) for entry in raw)


def _blocked_command(entry: object) -> BlockedCommand:
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
        raise ConfigError("each blocked_commands entry needs a `command` name")
    if entry.get("rule") not in _COMMAND_RULES:
        raise ConfigError(
            f"blocked command {entry['command']!r}: `rule` must be one of {list(_COMMAND_RULES)}"
        )
    arguments = entry.get("arguments") or []
    if not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments):
        raise ConfigError(f"blocked command {entry['command']!r}: `arguments` must be a list of text")
    reason = entry.get("reason") or f"{entry['command']} is blocked by the guard policy"
    return BlockedCommand(entry["command"], entry["rule"], str(reason), tuple(arguments))


def _alternatives(raw: Mapping[str, Any]) -> dict[str, str]:
    missing = [rule for rule in PRECEDENCE if not isinstance(raw.get(rule), str)]
    if missing:
        raise ConfigError(f"alternatives needs a text for each rule; missing {missing}")
    return {rule: raw[rule] for rule in PRECEDENCE}


def _tool_map(raw: Mapping[str, Any]) -> dict[str, ToolBinding]:
    bindings: dict[str, ToolBinding] = {}
    for tool, entry in raw.items():
        if not isinstance(entry, dict) or entry.get("action") not in _ACTIONS_OF_TOOLS:
            raise ConfigError(f"tool_map.{tool}: `action` must be one of {list(_ACTIONS_OF_TOOLS)}")
        if not isinstance(entry.get("field"), str):
            raise ConfigError(f"tool_map.{tool}: `field` must name a key of the tool input")
        bindings[str(tool)] = ToolBinding(entry["action"], entry["field"])
    return bindings


def _keys(merged: Mapping[str, Any], name: str) -> Keys:
    raw = merged[name]
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("tool"), str)
        or not isinstance(raw.get("input"), str)
    ):
        raise ConfigError(f"{name} needs `tool` and `input` key names")
    return Keys(raw["tool"], raw["input"], str(raw.get("directory") or ""))


def _require_strings(merged: Mapping[str, Any], key: str) -> None:
    value = merged[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{key} must be a list of text")


def _require_bool(merged: Mapping[str, Any], key: str) -> bool:
    value = merged[key]
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be true or false")
    return value


def _require_positive_int(merged: Mapping[str, Any], key: str) -> int:
    value = merged[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError(f"{key} must be a whole number of at least 1")
    return int(value)

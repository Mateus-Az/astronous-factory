"""Reads the roles configuration: bundled defaults, then the user's file on top.

It validates the shape and nothing else; what a role says lives in its text file.
"""

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from re import Pattern
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path
from astronous.quality.roles.errors import RoleError
from astronous.quality.roles.vocabulary import ACCESS_MODES, SECTIONS, VERDICTS

BUNDLED_CONFIG = Path(__file__).with_name("roles.yaml")
_NAME = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class Limits:
    max_findings: int
    max_diff_chars: int
    max_delivery_chars: int
    round_limit: int


@dataclass(frozen=True)
class StaticRules:
    max_lines: int
    data_notice: Pattern[str]
    read_only_notice: Pattern[str]
    forbidden: Pattern[str]
    negation: Pattern[str]


@dataclass(frozen=True)
class Role:
    name: str
    contract: str
    access: str
    sections: tuple[str, ...]
    aliases: tuple[str, ...] = ()
    images: bool = False

    @property
    def read_only(self) -> bool:
        return self.access == "read"


@dataclass(frozen=True)
class RolesConfig:
    limits: Limits
    rules: StaticRules
    tools: Mapping[str, tuple[str, ...]]
    result_tool: str
    texts_dir: Path | None
    roles: Mapping[str, Role]

    def role(self, name: str) -> Role:
        """Return the role called `name` or one of its aliases."""
        for role in self.roles.values():
            if name == role.name or name in role.aliases:
                return role
        known = ", ".join(sorted(self.roles))
        raise RoleError(f"unknown role {name!r}; use one of: {known}")

    def tools_for(self, role: Role) -> tuple[str, ...]:
        return self.tools[role.access]


def load_config(path: Path | None = None, environ: Mapping[str, str] = os.environ) -> RolesConfig:
    """Load the bundled defaults, then `path` or the user's `roles.yaml` merged over them."""
    raw: dict[str, Any] = read_yaml(BUNDLED_CONFIG, {})
    override_path = path if path is not None else config_path("roles", environ)
    if path is not None and not path.is_file():
        raise ConfigError(f"{path} does not exist; create it or drop the option")
    override = read_yaml(override_path)
    if override is not None and not isinstance(override, Mapping):
        raise ConfigError(f"{override_path} must hold a mapping of settings, not {type(override).__name__}")
    if override is None:
        return parse_config(raw)
    return parse_config(merge(raw, _with_texts_beside(override, override_path)))


def _with_texts_beside(override: Mapping[str, Any], file: Path) -> dict[str, Any]:
    """Make a relative `texts_dir` mean "next to the file that names it", not "where the command runs"."""
    texts = override.get("texts_dir")
    if not isinstance(texts, str) or not texts:
        return dict(override)
    return {**override, "texts_dir": str(file.resolve().parent / Path(texts).expanduser())}


def merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Merge nested mappings; any other value in `override` replaces the one in `base`."""
    merged = dict(base)
    for key, value in override.items():
        inner = merged.get(key)
        if isinstance(value, Mapping) and isinstance(inner, Mapping):
            merged[key] = merge(inner, value)
        else:
            merged[key] = value
    return merged


def parse_config(raw: Mapping[str, Any]) -> RolesConfig:
    """Build and validate a configuration from parsed YAML."""
    tools = _mapping(raw, "tools")
    result_tool = _text(raw, "result_tool")
    texts = raw.get("texts_dir")
    _require(texts is None or isinstance(texts, str), "texts_dir must be a folder name")
    roles = {name: _role(name, body) for name, body in _mapping(raw, "roles").items()}
    _require_distinct_names(roles.values())
    for mode in ACCESS_MODES:
        _require(mode in tools, f"tools.{mode} is missing")
    return RolesConfig(
        limits=_limits(_mapping(raw, "limits")),
        rules=_rules(_mapping(raw, "static_check")),
        tools={mode: _words(tools, mode) for mode in tools},
        result_tool=result_tool,
        texts_dir=Path(raw["texts_dir"]).expanduser() if raw.get("texts_dir") else None,
        roles=roles,
    )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConfigError(f"roles configuration: {message}")


def _mapping(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if not isinstance(value, Mapping) or not value:
        raise ConfigError(f"roles configuration: {key} must be a non-empty mapping")
    return value


def _text(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"roles configuration: {key} must be a non-empty string")
    return value


def _words(raw: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"roles configuration: {key} must be a list of strings")
    return tuple(value)


def _count(raw: Mapping[str, Any], key: str) -> int:
    value = raw.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ConfigError(f"roles configuration: {key} must be a positive integer")
    return value


def _limits(raw: Mapping[str, Any]) -> Limits:
    return Limits(*(_count(raw, name) for name in Limits.__dataclass_fields__))


def _pattern(raw: Mapping[str, Any], key: str) -> Pattern[str]:
    try:
        return re.compile(_text(raw, key), re.IGNORECASE)
    except re.error as error:
        raise ConfigError(f"roles configuration: {key} is not a valid regular expression: {error}") from error


def _word_pattern(raw: Mapping[str, Any], key: str) -> Pattern[str]:
    words = _words(raw, key)
    _require(bool(words), f"{key} must not be empty")
    return re.compile(r"\b(" + "|".join(re.escape(word) for word in words) + r")\b", re.IGNORECASE)


def _rules(raw: Mapping[str, Any]) -> StaticRules:
    return StaticRules(
        max_lines=_count(raw, "max_lines"),
        data_notice=_pattern(raw, "data_notice"),
        read_only_notice=_pattern(raw, "read_only_notice"),
        forbidden=_word_pattern(raw, "forbidden_words"),
        negation=_word_pattern(raw, "negation_words"),
    )


def _require_distinct_names(roles: Iterable[Role]) -> None:
    owners: dict[str, str] = {}
    for role in roles:
        for name in (role.name, *role.aliases):
            _require(owners.setdefault(name, role.name) == role.name, f"{name!r} names more than one role")


def _role(name: str, body: Any) -> Role:
    _require(
        isinstance(name, str) and _NAME.fullmatch(name) is not None,
        f"role name {name!r} must be letters, digits, `_` or `-`",
    )
    _require(isinstance(body, Mapping), f"role {name} must be a mapping")
    contract, access = body.get("contract"), body.get("access")
    _require(contract in VERDICTS, f"role {name}: contract must be one of {', '.join(VERDICTS)}")
    _require(access in ACCESS_MODES, f"role {name}: access must be one of {', '.join(ACCESS_MODES)}")
    sections = _words(body, "sections")
    unknown = sorted(set(sections) - set(SECTIONS))
    _require(not unknown, f"role {name}: unknown sections {unknown}; known: {', '.join(SECTIONS)}")
    aliases = _words(body, "aliases") if "aliases" in body else ()
    _require(
        all(_NAME.fullmatch(alias) for alias in aliases),
        f"role {name}: aliases must be letters, digits, `_` or `-`",
    )
    return Role(name, str(contract), str(access), sections, aliases, body.get("images") is True)

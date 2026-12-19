"""Settings of the mutation check: layered mappings in, one validated immutable value out."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common import paths
from astronous.common.errors import ConfigError
from astronous.quality.programs import split_command

MODES = ("report", "require")
SYNTAXES = ("python", "c_like")


@dataclass(frozen=True)
class LanguageRule:
    """How files with some extensions are mutated and how their build failures look."""

    name: str
    syntax: str
    extensions: tuple[str, ...]
    compiled: bool
    compile_error_pattern: re.Pattern[str] | None


@dataclass(frozen=True)
class Target:
    """A test target the command runs; `sources` is its number of source files when known."""

    name: str
    sources: int | None = None


@dataclass(frozen=True)
class MutationConfig:
    worktree: Path
    command: tuple[str, ...]
    base_ref: str
    targets: tuple[Target, ...]
    mode: str
    max_mutations: int
    time_limit_s: float
    base_time_limit_s: float | None
    min_run_timeout_s: float
    max_target_sources: int
    heavy_target_pattern: re.Pattern[str] | None
    ignored_paths_pattern: re.Pattern[str]
    skipped_lines_pattern: re.Pattern[str]
    languages: tuple[LanguageRule, ...]
    list_only: bool
    state_dir: Path
    run_id: str | None
    output_json: Path | None
    output_md: Path | None


def merge_settings(*layers: Mapping[str, Any]) -> dict[str, Any]:
    """Merge layers left to right; a later key wins, and `languages` merge by language name."""
    merged: dict[str, Any] = {}
    for layer in layers:
        languages = {**merged.get("languages", {}), **(layer.get("languages") or {})}
        merged.update(layer)
        merged["languages"] = languages
    return merged


def build_config(settings: Mapping[str, Any], environ: Mapping[str, str]) -> MutationConfig:
    """Validate merged settings.

    Raises:
        ConfigError: A value is missing, has the wrong type or is out of range; the message names the key.
    """
    worktree = Path(str(settings.get("worktree") or "")).resolve()
    if not settings.get("worktree") or not worktree.is_dir():
        raise ConfigError("`worktree` must be an existing directory; pass --worktree <path>")
    mode = settings["mode"]
    if mode not in MODES:
        raise ConfigError(f"`mode` must be one of {', '.join(MODES)}, got {mode!r}")
    base_ref = str(settings["base_ref"])
    if base_ref.startswith("-"):
        raise ConfigError(f"`base_ref` must be a Git revision, not an option, got {base_ref!r}")
    state_dir = Path(settings.get("state_dir") or paths.home(environ) / "mutation")
    return MutationConfig(
        worktree=worktree,
        command=_command(settings.get("command")),
        base_ref=base_ref,
        targets=tuple(_target(item) for item in settings.get("targets") or ()),
        mode=mode,
        max_mutations=_number(settings, "max_mutations", int, minimum=1),
        time_limit_s=_number(settings, "time_limit_s", float, minimum=0.1),
        base_time_limit_s=_optional_number(settings, "base_time_limit_s"),
        min_run_timeout_s=_number(settings, "min_run_timeout_s", float, minimum=0.05),
        max_target_sources=_number(settings, "max_target_sources", int, minimum=0),
        heavy_target_pattern=_pattern(settings.get("heavy_target_pattern")),
        ignored_paths_pattern=_required_pattern(settings, "ignored_paths_pattern"),
        skipped_lines_pattern=_required_pattern(settings, "skipped_lines_pattern"),
        languages=tuple(_language(name, rule) for name, rule in settings["languages"].items()),
        list_only=bool(settings.get("list_only")),
        state_dir=state_dir,
        run_id=settings.get("run_id"),
        output_json=_optional_path(settings.get("output_json")),
        output_md=_optional_path(settings.get("output_md")),
    )


def _command(value: Any) -> tuple[str, ...]:
    if not value:
        return ()
    if isinstance(value, str):
        try:
            return tuple(split_command(value))
        except ValueError as error:
            raise ConfigError(f"`command` is not valid shell text ({error}); close every quote") from error
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return tuple(value)
    raise ConfigError("`command` must be a string or a list of strings; `{file}` stands for the changed file")


def _target(item: Any) -> Target:
    if isinstance(item, str):
        return Target(item)
    if isinstance(item, Mapping) and "name" in item:
        sources = item.get("sources")
        if sources is not None and (isinstance(sources, bool) or not isinstance(sources, int) or sources < 0):
            raise ConfigError(f"target {item['name']!r}: `sources` must be a whole number of 0 or more")
        return Target(str(item["name"]), sources)
    raise ConfigError(f"each target must be a name or a mapping with `name` and `sources`, got {item!r}")


def _number(settings: Mapping[str, Any], key: str, kind: type, minimum: float) -> Any:
    try:
        if isinstance(settings[key], bool):
            raise TypeError
        value = kind(settings[key])
    except (KeyError, TypeError, ValueError) as error:
        raise ConfigError(f"`{key}` must be a number") from error
    if not math.isfinite(value):
        raise ConfigError(f"`{key}` must be a finite number, got {value}")
    if value < minimum:
        raise ConfigError(f"`{key}` must be at least {minimum}, got {value}")
    return value


def _optional_number(settings: Mapping[str, Any], key: str) -> float | None:
    return None if settings.get(key) is None else _number(settings, key, float, minimum=0.05)


def _pattern(value: Any) -> re.Pattern[str] | None:
    if not value:
        return None
    try:
        return re.compile(str(value))
    except re.error as error:
        raise ConfigError(f"{value!r} is not a valid regular expression: {error}") from error


def _required_pattern(settings: Mapping[str, Any], key: str) -> re.Pattern[str]:
    pattern = _pattern(settings.get(key))
    if pattern is None:
        raise ConfigError(f"`{key}` is required")
    return pattern


def _optional_path(value: Any) -> Path | None:
    return Path(value) if value else None


def _language(name: str, rule: Mapping[str, Any]) -> LanguageRule:
    if rule.get("syntax") not in SYNTAXES:
        raise ConfigError(f"language {name}: `syntax` must be one of {', '.join(SYNTAXES)}")
    extensions = rule.get("extensions") or ()
    if not isinstance(extensions, list | tuple) or not all(isinstance(item, str) for item in extensions):
        raise ConfigError(f"language {name}: `extensions` must be a list of file endings such as .go")
    return LanguageRule(
        name=name,
        syntax=rule["syntax"],
        extensions=tuple(extensions),
        compiled=bool(rule.get("compiled")),
        compile_error_pattern=_pattern(rule.get("compile_error_pattern")),
    )

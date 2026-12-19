"""Reads the signals configuration: bundled defaults, then the user's file, then explicit overrides. Decides nothing."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path
from astronous.observability.signals.budget import Budget
from astronous.observability.signals.model import Limits
from astronous.observability.signals.sources import CommandSource, FileSource, Source

BUNDLED_CONFIG = Path(__file__).with_name("defaults.yaml")
_MINIMUMS = {
    "max_opens_per_window": 1,
    "max_open": 1,
    "max_cases": 1,
    "max_facts": 1,
    "max_source_bytes": 1,
    "outbox_max_files": 1,
}
_SECONDS = ("window_s", "add_interval_s", "source_timeout_s")


@dataclass(frozen=True)
class Settings:
    limits: Limits
    max_facts: int
    max_source_bytes: int
    outbox_max_files: int
    sources: tuple[Source, ...]
    budgets: Mapping[tuple[str, str], Budget]


def load_settings(
    environ: Mapping[str, str] = os.environ, overrides: Mapping[str, Any] | None = None
) -> Settings:
    """Return the settings: bundled defaults, then `$ASTRONOUS_HOME/config/signals.yaml`, then `overrides`.

    Raises:
        ConfigError: A key is unknown, or a value has the wrong shape.
    """
    merged: dict[str, Any] = dict(read_yaml(BUNDLED_CONFIG, {}))
    user_file = config_path("signals", environ)
    user = read_yaml(user_file, {}) or {}
    if not isinstance(user, dict):
        raise ConfigError(f"signals: {user_file} must hold a mapping of settings")
    for layer in (user, overrides or {}):
        unknown = sorted(set(layer) - set(merged))
        if unknown:
            raise ConfigError(
                f"signals: unknown setting(s) {', '.join(unknown)}; see docs/modules/signals.md"
            )
        merged.update(layer)
    return _build(merged)


def _build(values: Mapping[str, Any]) -> Settings:
    numbers = {name: _integer(values[name], name, minimum) for name, minimum in _MINIMUMS.items()}
    seconds = {name: _number(values[name], name) for name in _SECONDS}
    limits = Limits(
        numbers["max_opens_per_window"],
        seconds["window_s"],
        numbers["max_open"],
        numbers["max_cases"],
        seconds["add_interval_s"],
    )
    return Settings(
        limits=limits,
        max_facts=numbers["max_facts"],
        max_source_bytes=numbers["max_source_bytes"],
        outbox_max_files=numbers["outbox_max_files"],
        sources=_sources(values["sources"], numbers["max_source_bytes"], seconds["source_timeout_s"]),
        budgets=_budgets(values["budgets"]),
    )


def _sources(raw: Any, max_bytes: int, timeout_s: float) -> tuple[Source, ...]:
    if not isinstance(raw, list):
        raise ConfigError("signals: `sources` must be a list")
    sources = [_source(entry, max_bytes, timeout_s) for entry in raw]
    names = [source.name for source in sources]
    if len(set(names)) != len(names):
        raise ConfigError("signals: source names must be unique")
    return tuple(sources)


def _source(entry: Any, max_bytes: int, timeout_s: float) -> Source:
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"]:
        raise ConfigError("signals: each source needs a `name`")
    name, kind = entry["name"], entry.get("type")
    every = _number(entry.get("every_s", 0), f"{name}.every_s")
    if kind == "command":
        argv = entry.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(item, str) and item for item in argv):
            raise ConfigError(f"signals: source {name} needs `argv`, a list of strings (no shell)")
        return CommandSource(
            name,
            tuple(argv),
            every,
            _number(entry.get("timeout_s", timeout_s), f"{name}.timeout_s"),
            max_bytes,
        )
    if kind == "file":
        if not isinstance(entry.get("path"), str) or not entry["path"]:
            raise ConfigError(f"signals: source {name} needs `path`")
        return FileSource(name, Path(entry["path"]).expanduser(), every, max_bytes)
    raise ConfigError(f"signals: source {name} has type {kind!r}; use `command` or `file`")


def _budgets(raw: Any) -> dict[tuple[str, str], Budget]:
    if not isinstance(raw, dict):
        raise ConfigError("signals: `budgets` must map a project to its metrics")
    budgets: dict[tuple[str, str], Budget] = {}
    for project, metrics in raw.items():
        if not isinstance(metrics, dict):
            raise ConfigError(f"signals: budgets for {project} must map metric names to budgets")
        for metric, entry in metrics.items():
            budgets[(str(project), str(metric))] = _budget(str(metric), entry)
    return budgets


def _budget(metric: str, entry: Any) -> Budget:
    if not isinstance(entry, dict) or "limit" not in entry:
        raise ConfigError(f"signals: budget {metric} needs a `limit`")
    unknown = sorted(
        set(entry) - {"limit", "direction", "unit", "noise_sigmas", "min_noise_ratio", "regression_ratio"}
    )
    direction = entry.get("direction", "max")
    if unknown or direction not in ("max", "min"):
        raise ConfigError(
            f"signals: budget {metric} has unknown keys {unknown} or a direction other than max or min"
        )
    return Budget(
        metric=metric,
        limit=_number(entry["limit"], f"{metric}.limit"),
        direction=direction,
        unit=str(entry.get("unit", "")),
        noise_sigmas=_number(entry.get("noise_sigmas", 3), f"{metric}.noise_sigmas"),
        min_noise_ratio=_number(entry.get("min_noise_ratio", 0.05), f"{metric}.min_noise_ratio"),
        regression_ratio=_number(entry.get("regression_ratio", 0.1), f"{metric}.regression_ratio"),
    )


def _integer(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"signals: `{name}` must be a whole number of at least {minimum}")
    return int(value)


def _number(value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or value != value
        or value < 0
        or value == float("inf")
    ):
        raise ConfigError(f"signals: `{name}` must be a number of zero or more")
    return float(value)

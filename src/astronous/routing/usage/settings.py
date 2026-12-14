"""Configuration of the usage module: shipped defaults, overridden by the user's file.

Parses and validates; reads nothing else.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import ConfigError
from astronous.routing.usage.pricing import PriceTable
from astronous.routing.usage.sources import SourceSpec, parse_sources

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")
_QUOTA_NUMBERS = (
    "default_ceiling_pct",
    "critical_hours",
    "min_useful_margin_pct",
    "series_hours",
    "min_series_minutes",
    "retention_days",
)


@dataclass(frozen=True)
class QuotaRules:
    default_ceiling_pct: float = 100.0
    ceilings: Mapping[str, float] = field(default_factory=dict)
    window_hours: Mapping[str, float] = field(default_factory=dict)
    main_window: str = "long"
    critical_hours: float = 4.0
    critical_runs: int = 2
    min_useful_margin_pct: float = 10.0
    series_hours: float = 6.0
    min_series_minutes: float = 30.0
    retention_days: float = 14.0
    expected: tuple[str, ...] = ()

    def ceiling(self, provider: str, account: str) -> float:
        """Return the ceiling of an account: its own, else its provider's, else the default."""
        for key in (f"{provider}:{account}", provider):
            if key in self.ceilings:
                return float(self.ceilings[key])
        return self.default_ceiling_pct


@dataclass(frozen=True)
class Settings:
    idle_gap_seconds: float
    kinds_file: Path | None
    sources: tuple[SourceSpec, ...]
    prices: PriceTable
    quota: QuotaRules


def load_settings(user_file: Path | None = None) -> Settings:
    """Load the defaults and apply the user's file over them.

    Raises:
        ConfigError: a file is not valid YAML, or a value is missing or has the wrong type.
    """
    merged = files.read_yaml(DEFAULTS_PATH, {})
    if user_file is not None:
        merged = _merge(merged, files.read_yaml(user_file, {}) or {})
    return _build(merged)


def _merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        inner = result.get(key)
        result[key] = (
            _merge(inner, value) if isinstance(inner, Mapping) and isinstance(value, Mapping) else value
        )
    return result


_TOP_KEYS = frozenset({"idle_gap_seconds", "kinds_file", "sources", "prices", "quota"})


def _build(raw: Mapping[str, Any]) -> Settings:
    unknown = sorted(set(raw) - _TOP_KEYS)
    if unknown:
        raise ConfigError(f"usage configuration has unknown keys {unknown}; allowed: {sorted(_TOP_KEYS)}")
    kinds_file = raw.get("kinds_file")
    return Settings(
        idle_gap_seconds=_number(raw.get("idle_gap_seconds"), "idle_gap_seconds"),
        kinds_file=Path(kinds_file).expanduser() if kinds_file else None,
        sources=parse_sources(raw.get("sources") or []),
        prices=PriceTable(raw.get("prices") or {}),
        quota=_quota_rules(raw.get("quota") or {}),
    )


def _quota_rules(raw: Mapping[str, Any]) -> QuotaRules:
    known = set(QuotaRules.__dataclass_fields__)
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"quota has unknown keys {unknown}; allowed: {sorted(known)}")
    values = {**raw, **{name: _number(raw[name], f"quota.{name}") for name in _QUOTA_NUMBERS if name in raw}}
    values["critical_runs"] = int(
        _number(raw.get("critical_runs", QuotaRules.critical_runs), "quota.critical_runs")
    )
    values["ceilings"] = _named_numbers(raw.get("ceilings"), "quota.ceilings")
    values["window_hours"] = _named_numbers(raw.get("window_hours"), "quota.window_hours")
    if not all(values["window_hours"].values()):
        raise ConfigError("quota.window_hours needs lengths above zero; fix the usage configuration")
    if not isinstance(values.get("main_window", QuotaRules.main_window), str):
        raise ConfigError("quota.main_window must be a window name; fix the usage configuration")
    values["expected"] = _account_ids(raw.get("expected"))
    return QuotaRules(**values)


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise ConfigError(f"{where} must be a number of zero or more; fix the usage configuration")
    return float(value)


def _named_numbers(raw: Any, where: str) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{where} must map names to numbers; fix the usage configuration")
    return {str(name): _number(value, f"{where}.{name}") for name, value in raw.items()}


def _account_ids(raw: Any) -> tuple[str, ...]:
    for item in raw or ():
        provider, _, account = item.partition(":") if isinstance(item, str) else ("", "", "")
        if not provider or not account:
            raise ConfigError(f"quota.expected has {item!r}; write each as `provider:account`")
    return tuple(raw or ())

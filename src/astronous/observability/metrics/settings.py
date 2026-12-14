"""Metrics settings: packaged defaults plus the user's overrides. Reads files; decides nothing."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")
_TEXT_LISTS = (
    "stages",
    "waiting_stages",
    "rework_stages",
    "return_outcomes",
    "batch_timings",
)
_POSITIVE_INTEGERS = ("min_samples", "high_confidence_samples", "simulation_rounds", "max_outliers")


@dataclass(frozen=True)
class Settings:
    items_glob: str
    batches_glob: str
    summary_file: str
    stages: tuple[str, ...]
    start_stage: str
    done_stage: str
    waiting_stages: frozenset[str]
    rework_stages: frozenset[str]
    return_outcomes: frozenset[str]
    integrated_batch_state: str
    batch_timings: tuple[str, ...]
    min_samples: int
    high_confidence_samples: int
    recent_hours: float
    forecast_label: str
    forecast_percentiles: tuple[float, float, float]
    simulation_rounds: int
    max_outliers: int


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
    _check_types(values)
    stages = tuple(values["stages"])
    _check_stage_names(values, stages)
    _check_summary_file(values["summary_file"])
    percentiles = _percentiles(values["forecast_percentiles"])
    return Settings(
        items_glob=values["items_glob"],
        batches_glob=values["batches_glob"],
        summary_file=values["summary_file"],
        stages=stages,
        start_stage=values["start_stage"],
        done_stage=values["done_stage"],
        waiting_stages=frozenset(values["waiting_stages"]),
        rework_stages=frozenset(values["rework_stages"]),
        return_outcomes=frozenset(values["return_outcomes"]),
        integrated_batch_state=values["integrated_batch_state"],
        batch_timings=tuple(values["batch_timings"]),
        min_samples=values["min_samples"],
        high_confidence_samples=values["high_confidence_samples"],
        recent_hours=float(values["recent_hours"]),
        forecast_label=values["forecast_label"],
        forecast_percentiles=percentiles,
        simulation_rounds=values["simulation_rounds"],
        max_outliers=values["max_outliers"],
    )


def _check_types(values: Mapping[str, Any]) -> None:
    for key in _TEXT_LISTS:
        entries = values[key]
        if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
            raise ConfigError(f"metrics: {key} must be a list of names, got {entries!r}")
    for key in _POSITIVE_INTEGERS:
        if not isinstance(values[key], int) or isinstance(values[key], bool) or values[key] < 1:
            raise ConfigError(f"metrics: {key} must be a positive integer, got {values[key]!r}")
    if not isinstance(values["recent_hours"], int | float) or values["recent_hours"] <= 0:
        raise ConfigError(f"metrics: recent_hours must be positive, got {values['recent_hours']!r}")


def _check_summary_file(name: Any) -> None:
    path = PurePosixPath(str(name))
    if path.is_absolute() or ".." in path.parts:
        raise ConfigError(f"metrics: summary_file must stay inside the records folder, got {name!r}")


def _check_stage_names(values: Mapping[str, Any], stages: tuple[str, ...]) -> None:
    if values["start_stage"] not in stages:
        raise ConfigError(f"metrics: start_stage {values['start_stage']!r} is not in stages {list(stages)}")
    if values["done_stage"] in stages:
        raise ConfigError(f"metrics: done_stage {values['done_stage']!r} must not be listed in stages")
    for key in ("waiting_stages", "rework_stages"):
        stray = sorted(set(values[key]) - set(stages))
        if stray:
            raise ConfigError(f"metrics: {key} names unknown stage(s) {stray}; add them to stages")


def _percentiles(raw: Any) -> tuple[float, float, float]:
    valid = isinstance(raw, list) and len(raw) == 3 and all(isinstance(q, int | float) for q in raw)
    if not valid or not 0 <= raw[0] <= raw[1] <= raw[2] <= 100:
        raise ConfigError(
            f"metrics: forecast_percentiles must be three ascending values in 0..100, got {raw!r}"
        )
    return float(raw[0]), float(raw[1]), float(raw[2])

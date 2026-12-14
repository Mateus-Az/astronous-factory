"""Options of the merge train: packaged defaults with the user's file on top, checked before anything runs."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS = Path(__file__).with_name("defaults.yaml")
_LISTS = ("runner", "known_failures", "standard_risks", "isolated_areas", "union_files")
_REF_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
_PATHS = ("repository", "candidates_file", "worktrees_dir")
_MINIMUMS = {
    "max_lanes": 1,
    "max_standard_batch": 1,
    "max_isolated_batch": 1,
    "retries": 1,
    "max_unstable_rounds": 1,
    "max_runs": 1,
}


@dataclass(frozen=True)
class UniqueDeclaration:
    files: tuple[str, ...]
    pattern: str


@dataclass(frozen=True)
class Settings:
    """`defaults.yaml` explains each field."""

    repository: Path
    remote: str
    target: str
    candidates_file: Path
    worktrees_dir: Path
    runner: tuple[str, ...]
    runner_timeout_s: float
    known_failures: tuple[str, ...]
    max_lanes: int
    max_standard_batch: int
    max_isolated_batch: int
    standard_risks: tuple[str, ...]
    isolated_areas: tuple[str, ...]
    retries: int
    max_unstable_rounds: int
    max_runs: int
    union_files: tuple[str, ...]
    unique_declarations: tuple[UniqueDeclaration, ...]


def load_settings(user_file: Path, state_dir: Path) -> Settings:
    return parse_settings(read_yaml(user_file, {}) or {}, state_dir)


def parse_settings(overrides: Mapping[str, Any], state_dir: Path) -> Settings:
    """Combine `overrides` with the packaged defaults. Empty and relative paths are places under `state_dir`.

    Raises:
        ConfigError: A key is unknown, a value has the wrong type, or the repository is missing.
    """
    if not isinstance(overrides, Mapping):
        raise ConfigError("merge_train: the configuration must be a mapping of keys to values")
    unknown = sorted(set(overrides) - {item.name for item in fields(Settings)})
    if unknown:
        raise ConfigError(f"merge_train: unknown option {', '.join(unknown)}; defaults.yaml lists them all")
    values = {**read_yaml(DEFAULTS), **overrides}
    _check_scalars(values)
    lists = {name: _texts(values[name], name) for name in _LISTS}
    # Git resolves a relative path against the clone, Python against the current directory.
    places = state_dir.absolute()
    paths = {
        "repository": Path(values["repository"]).expanduser().absolute(),
        "candidates_file": places / Path(values["candidates_file"] or "candidates.json").expanduser(),
        "worktrees_dir": places / Path(values["worktrees_dir"] or "worktrees").expanduser(),
    }
    if not isinstance(values["unique_declarations"], list | None):
        raise ConfigError("merge_train.unique_declarations must be a list")
    unique = tuple(_unique(item) for item in values["unique_declarations"] or ())
    return Settings(**{**values, **lists, **paths, "unique_declarations": unique})


def _check_scalars(values: Mapping[str, Any]) -> None:
    for name in _PATHS:
        if not isinstance(values[name], str):
            raise ConfigError(f"merge_train.{name} must be a path, not {values[name]!r}")
    if not values["repository"]:
        raise ConfigError("merge_train.repository is empty; set it to the local clone of the project")
    for name in ("remote", "target"):
        if not _REF_NAME.fullmatch(str(values[name])):
            raise ConfigError(f"merge_train.{name} is not a valid Git name: {values[name]!r}")
    for name, least in _MINIMUMS.items():
        value = values[name]
        if isinstance(value, bool) or not isinstance(value, int) or value < least:
            raise ConfigError(f"merge_train.{name} must be a whole number, {least} or more")
    timeout = values["runner_timeout_s"]
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or not 1 <= timeout < math.inf:
        raise ConfigError("merge_train.runner_timeout_s must be a number of seconds, 1 or more")


def _texts(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"merge_train.{name} must be a list of texts")
    return tuple(value)


def _unique(item: Any) -> UniqueDeclaration:
    if not isinstance(item, Mapping) or set(item) != {"files", "pattern"}:
        raise ConfigError("merge_train.unique_declarations: each entry needs exactly `files` and `pattern`")
    return UniqueDeclaration(_texts(item["files"], "unique_declarations.files"), str(item["pattern"]))

"""Reads the configuration: shipped defaults, then the person's file on top. Every mistake names its key."""

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.names import problem_of
from astronous.config.units import parse_duration, parse_size
from astronous.execution.workspaces.model import CacheAccess, Limits, Project, Settings

_DEFAULTS = Path(__file__).with_name("defaults.yaml")
_PROJECT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PROJECT_KEYS = frozenset(
    {
        "repository",
        "base",
        "prepare",
        "key_files",
        "versions",
        "ready",
        "timeout",
        "environment",
        "inherit",
        "caches",
    }
)
T = TypeVar("T")


def load_settings(path: Path) -> Settings:
    """Read the person's file; without one there are only defaults and no project.

    Raises:
        ConfigError: The file is malformed or a value is wrong.
    """
    return parse_settings(read_yaml(path) or {})


def parse_settings(values: Any) -> Settings:
    """Complete and check a configuration that was already read."""
    shipped = read_yaml(_DEFAULTS)
    given = _mapping(values, "the file", frozenset(shipped))
    limits = {**shipped["limits"], **_mapping(given.get("limits"), "limits", frozenset(shipped["limits"]))}
    projects = _mapping(given.get("projects"), "projects")
    shared = _mapping(given.get("defaults"), "defaults", _PROJECT_KEYS - {"repository"})
    settings = Settings(
        limits=Limits(
            copies=_count(limits["copies"], "limits.copies"),
            disk=_read(parse_size, limits["disk"], "limits.disk"),
            keep_free=_read(parse_size, limits["keep_free"], "limits.keep_free"),
            cache=_read(parse_size, limits["cache"], "limits.cache"),
        ),
        lease_s=_read(parse_duration, given.get("lease", shipped["lease"]), "lease"),
        retry_after_s=_read(parse_duration, given.get("retry_after", shipped["retry_after"]), "retry_after"),
        projects={name: parse_project(name, value, shared) for name, value in projects.items()},
    )
    for name in settings.projects:
        if problem := problem_of(name, settings.projects):
            raise ConfigError(f"projects.{name}: {problem}; choose another name")
    return settings


def parse_project(name: str, values: Any, shared: Mapping[str, Any] | None = None) -> Project:
    """Check one project. `shared` has the person's defaults for all of them."""
    place = f"projects.{name}"
    if not isinstance(name, str) or not _PROJECT_NAME.fullmatch(name):
        raise ConfigError(f"{place}: a name has letters, digits, `.`, `_` and `-`, and at most 64 of them")
    given = _mapping(values, place, _PROJECT_KEYS)
    merged = {**read_yaml(_DEFAULTS)["defaults"], **(shared or {}), **given}
    project = Project(
        name=name,
        repository=_repository(merged.get("repository"), f"{place}.repository"),
        base=_text(merged["base"], f"{place}.base"),
        prepare=_commands(merged["prepare"], f"{place}.prepare"),
        key_files=_texts(merged["key_files"], f"{place}.key_files"),
        versions=_commands(merged["versions"], f"{place}.versions"),
        ready=_count(merged["ready"], f"{place}.ready"),
        timeout_s=_read(parse_duration, merged["timeout"], f"{place}.timeout"),
        environment=_environment(merged["environment"], f"{place}.environment"),
        inherit=tuple(
            _variable(item, f"{place}.inherit") for item in _texts(merged["inherit"], f"{place}.inherit")
        ),
        caches=_caches(merged["caches"], f"{place}.caches"),
    )
    if project.prepare and not project.key_files:
        raise ConfigError(
            f"{place}.key_files: name the files that decide what `prepare` installs, such as a lock file"
        )
    return project


def _repository(value: Any, place: str) -> Path:
    path = Path(_text(value, place)).expanduser()
    if not path.is_absolute():
        raise ConfigError(f"{place}: must be the full path of a local Git repository, not {value!r}")
    return path


def _caches(value: Any, place: str) -> dict[str, CacheAccess]:
    found = {}
    for name, access in _mapping(value, place).items():
        try:
            found[_variable(name, place)] = CacheAccess(access)
        except ValueError as error:
            raise ConfigError(f"{place}.{name}: must be read_only or private, not {access!r}") from error
    return found


def _environment(value: Any, place: str) -> dict[str, str]:
    return {
        _variable(name, place): _text(item, f"{place}.{name}")
        for name, item in _mapping(value, place).items()
    }


def _variable(name: Any, place: str) -> str:
    if not isinstance(name, str) or not _VARIABLE.fullmatch(name):
        raise ConfigError(f"{place}: {name!r} is not the name of an environment variable")
    return name


def _commands(value: Any, place: str) -> tuple[tuple[str, ...], ...]:
    if not isinstance(value, list) or not all(isinstance(item, list) and item for item in value):
        raise ConfigError(
            f"{place}: must be a list of commands, each a list such as [npm, ci]; no shell is used"
        )
    return tuple(_texts(item, place) for item in value)


def _texts(value: Any, place: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ConfigError(f"{place}: must be a list, not {value!r}")
    return tuple(_text(item, place) for item in value)


def _text(value: Any, place: str) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ConfigError(
            f"{place}: must be a text, not {value!r}; put quotes around numbers and yes/no words"
        )
    return value


def _count(value: object, place: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000:
        raise ConfigError(f"{place}: must be a whole number from 0 to 10000, not {value!r}")
    return value


def _read(parse: Callable[[object], T], value: Any, place: str) -> T:
    try:
        return parse(value)
    except ConfigError as error:
        raise ConfigError(f"{place}: {error}") from error


def _mapping(value: Any, place: str, known: frozenset[str] | None = None) -> Mapping[Any, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{place}: must be a mapping of names to values, not {value!r}")
    unknown = sorted(str(key) for key in value if known is not None and key not in known)
    if unknown:
        raise ConfigError(
            f"{place}: unknown key {', '.join(unknown)}; known: {', '.join(sorted(known or ()))}"
        )
    return value

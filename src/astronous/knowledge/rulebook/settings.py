"""Options: the bundled defaults, overridden key by key by the user's file. An unknown option is an error."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

_DEFAULTS = Path(__file__).with_name("defaults.yaml")
_MIN_BYTES = 500


@dataclass(frozen=True)
class Settings:
    folder: Path | None
    max_bytes: int
    command_seconds: float
    pattern_seconds: float
    trusted_projects: tuple[str, ...]


def build_settings(overrides: Mapping[str, Any]) -> Settings:
    """Apply a person's options over the defaults.

    Raises:
        ConfigError: An option is unknown or has the wrong type.
    """
    values = {**read_yaml(_DEFAULTS), **overrides}
    unknown = set(values) - set(Settings.__dataclass_fields__)
    if unknown:
        allowed = ", ".join(Settings.__dataclass_fields__)
        raise ConfigError(
            f"unknown rulebook option(s) {', '.join(sorted(map(str, unknown)))}; allowed: {allowed}"
        )
    folder, projects = values["folder"], values["trusted_projects"]
    if folder is not None and not (isinstance(folder, str) and Path(folder).expanduser().is_absolute()):
        raise ConfigError("rulebook option `folder` must be an absolute path, or start with ~")
    if not isinstance(projects, list) or not all(isinstance(name, str) for name in projects):
        raise ConfigError("rulebook option `trusted_projects` must be a list of project names")
    return Settings(
        folder=Path(folder).expanduser() if folder else None,
        max_bytes=int(_amount(values, "max_bytes", _MIN_BYTES)),
        command_seconds=_amount(values, "command_seconds", 0.1),
        pattern_seconds=_amount(values, "pattern_seconds", 0.1),
        trusted_projects=tuple(projects),
    )


def load_settings(user_file: Path | None = None) -> Settings:
    """Read the options from a file; a missing file means the defaults."""
    written = read_yaml(user_file, {}) if user_file else {}
    if not isinstance(written or {}, dict):
        raise ConfigError(f"{user_file} must hold options like `max_bytes: 6000`")
    return build_settings(written or {})


def _amount(values: Mapping[str, Any], name: str, minimum: float) -> float:
    value = values[name]
    if isinstance(value, bool) or not isinstance(value, int | float) or not minimum <= value < float("inf"):
        raise ConfigError(f"rulebook option `{name}` must be a number from {minimum:g}")
    return float(value)

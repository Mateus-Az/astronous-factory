"""Loads and validates the configuration: shipped defaults, then the user's file on top.

Parsing lives here so a rule receives typed values and never reads a file or a pattern string.
"""

import re
from collections.abc import Mapping
from dataclasses import MISSING, Field, dataclass, field, fields
from pathlib import Path
from typing import Any, get_origin

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS_PATH = Path(__file__).with_name("defaults.yaml")
_NUMBER = int | float
_ACCEPTED: dict[Any, Any] = {bool: bool, float: _NUMBER, int: int}
_EXPECTED = {
    bool: "true or false",
    str: "a text",
    int: "a whole number, zero or more",
    _NUMBER: "a number, zero or more",
}


def _pattern(flags: int = 0) -> Any:
    return field(metadata={"regex": flags})


def _name_pattern(flags: int = 0) -> Any:
    """A pattern whose group 1 is the name it finds."""
    return field(metadata={"regex": flags, "captures_name": True})


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int
    git_timeout_s: float
    binary_suffixes: tuple[str, ...]
    ignored_globs: tuple[str, ...]


@dataclass(frozen=True)
class Registry:
    """Names declared across files that must each be declared once, and optionally listed in a reference."""

    name: str
    files: tuple[str, ...]
    declaration: re.Pattern[str] = _name_pattern(re.MULTILINE)
    reference: str | None = None
    reference_name: re.Pattern[str] = field(
        default=re.compile(r"^(?!#)(\S+)", re.MULTILINE),
        metadata={"regex": re.MULTILINE, "captures_name": True},
    )


@dataclass(frozen=True)
class Layout:
    shader_globs: tuple[str, ...]
    push_constant_limit: int


@dataclass(frozen=True)
class Mirror:
    """Changing a file that fits `when` obliges the tests in `require` to run."""

    when: tuple[str, ...]
    require: tuple[str, ...]


@dataclass(frozen=True)
class Licenses:
    asset_globs: tuple[str, ...]
    notice_files: tuple[str, ...]
    forbidden: re.Pattern[str] = _pattern()
    exempt: re.Pattern[str] = _pattern()
    manifest: str | None = None


@dataclass(frozen=True)
class Guards:
    protected: tuple[str, ...]
    test_globs: tuple[str, ...]
    focused: tuple[re.Pattern[str], ...] = _pattern()
    disabled: tuple[re.Pattern[str], ...] = _pattern()
    assertion: re.Pattern[str] = _pattern()
    justification: re.Pattern[str] = _pattern()


@dataclass(frozen=True)
class Areas:
    """What a change may touch besides the areas its request declared."""

    enforced: bool
    also: tuple[str, ...]


@dataclass(frozen=True)
class TestCatalog:
    """Where tests are declared, so a requested test that does not exist is caught."""

    sources: tuple[str, ...]
    declaration: re.Pattern[str] = _name_pattern()


@dataclass(frozen=True)
class Config:
    base_candidates: tuple[str, ...]
    limits: Limits
    registries: tuple[Registry, ...]
    layout: Layout
    mirrors: tuple[Mirror, ...]
    licenses: Licenses
    guards: Guards
    areas: Areas
    tests: TestCatalog


def load_config(user_file: Path | None = None) -> Config:
    """Merge the user's file over the defaults and validate the result.

    Raises:
        ConfigError: A key is unknown, a value has the wrong shape or a pattern does not compile.
    """
    return build_config(_read_user_file(user_file))


def build_config(overrides: Mapping[str, Any]) -> Config:
    """Lay settings over the defaults and validate the result.

    Raises:
        ConfigError: A key is unknown, a value has the wrong shape or a pattern does not compile.
    """
    merged = _merge(read_yaml(DEFAULTS_PATH, {}), overrides)
    unknown = set(merged) - {item.name for item in fields(Config)}
    if unknown:
        raise ConfigError(f"unknown configuration key(s) {sorted(unknown)}; see docs/modules/precheck.md")
    return Config(
        base_candidates=tuple(
            _checked(name, str, "base_candidates")
            for name in _entries(merged["base_candidates"], "base_candidates")
        ),
        limits=_build(Limits, merged["limits"], "limits"),
        registries=tuple(
            _build(Registry, raw, "registries") for raw in _entries(merged["registries"], "registries")
        ),
        layout=_build(Layout, merged["layout"], "layout"),
        mirrors=tuple(_build(Mirror, raw, "mirrors") for raw in _entries(merged["mirrors"], "mirrors")),
        licenses=_build(Licenses, merged["licenses"], "licenses"),
        guards=_build(Guards, merged["guards"], "guards"),
        areas=_build(Areas, merged["areas"], "areas"),
        tests=_build(TestCatalog, merged["tests"], "tests"),
    )


def _read_user_file(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    if not path.is_file():
        raise ConfigError(f"configuration file {path} does not exist; create it or drop the option")
    loaded = read_yaml(path, {})
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path} must hold a mapping of sections, not {type(loaded).__name__}")
    return loaded


def _merge(defaults: dict[str, Any], user: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    for key, value in user.items():
        both_mappings = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = {**merged[key], **value} if both_mappings else value
    return merged


def _build(cls: type, raw: Any, where: str) -> Any:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping, got {type(raw).__name__}")
    known = {item.name: item for item in fields(cls)}
    unknown = set(raw) - set(known)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {sorted(unknown)}; allowed: {sorted(known)}")
    missing = [name for name, item in known.items() if name not in raw and item.default is MISSING]
    if missing:
        raise ConfigError(f"{where}: missing key(s) {missing}")
    return cls(**{name: _convert(known[name], value, where) for name, value in raw.items()})


def _entries(value: Any, place: str) -> list[Any]:
    """Refuse anything but a list. Read letter by letter, a lone text would switch a rule off in silence."""
    if not isinstance(value, list):
        raise ConfigError(f"{place}: expected a list, got {type(value).__name__}")
    return value


def _convert(item: Field[Any], value: Any, where: str) -> Any:
    place = f"{where}.{item.name}"
    if get_origin(item.type) is tuple:
        return tuple(_convert_one(item, entry, place) for entry in _entries(value, place))
    return None if value is None and item.default is None else _convert_one(item, value, place)


def _convert_one(item: Field[Any], value: Any, place: str) -> Any:
    if "regex" not in item.metadata:
        return _checked(value, _ACCEPTED.get(item.type, str), place)
    pattern = _compile(value, item.metadata["regex"], place)
    if item.metadata.get("captures_name") and not pattern.groups:
        raise ConfigError(f"{place}: the pattern needs one group that captures the name")
    return pattern


def _checked(value: Any, accepted: Any, place: str) -> Any:
    is_negative = isinstance(value, int | float) and value < 0
    if isinstance(value, bool) != (accepted is bool) or not isinstance(value, accepted) or is_negative:
        raise ConfigError(f"{place}: {value!r} is not {_EXPECTED[accepted]}")
    return value


def _compile(text: Any, flags: int, where: str) -> re.Pattern[str]:
    try:
        return re.compile(text, flags)
    except (re.error, TypeError) as error:
        raise ConfigError(
            f"{where}: {text!r} is not a valid pattern ({error}); fix the expression"
        ) from error

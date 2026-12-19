"""Reads the sandbox configuration: bundled defaults, then the user's file on top.

Unknown keys are errors: a misspelled limit must not silently stay at its default.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.safety.sandbox.hosts import parse_host
from astronous.safety.sandbox.model import Level, Limits, Role
from astronous.safety.sandbox.system import backend_problem

BUNDLED_CONFIG = Path(__file__).with_name("defaults.yaml")
BACKENDS = ("bubblewrap", "container", "plain")
SIZE_UNITS = {"": 1, "KB": 1 << 10, "MB": 1 << 20, "GB": 1 << 30, "TB": 1 << 40}
TIME_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600}
SIZES = ("memory", "disk", "keep_free", "temporary", "output")
COUNTS = ("processes", "open_files")
MAY_BE_ZERO = ("keep_free",)


@dataclass(frozen=True)
class Config:
    minimum: Level
    backends: tuple[str, ...]
    container_image: str | None
    container_programs: tuple[str, ...]
    toolchain: tuple[Path, ...]
    hidden: tuple[Path, ...]
    environment: tuple[str, ...]
    roles: Mapping[str, Role]


def parse_level(value: Any) -> Level:
    names = [level.label for level in Level]
    if value not in names:
        raise ConfigError(f"sandbox: minimum must be one of {', '.join(names)}, not {value!r}")
    return Level[value.upper()]


def load_config(user_file: Path | None = None, home: Path | None = None) -> Config:
    """Return the settings of `user_file` over the bundled ones.

    Raises:
        ConfigError: A key is unknown or a value has the wrong shape.
    """
    settings = dict(read_yaml(BUNDLED_CONFIG))
    user = (read_yaml(user_file) if user_file else None) or {}
    _known(user, settings, "the settings")
    if "backends" in user:
        for name in _texts(user["backends"], "backends"):
            problem = backend_problem(name)
            if problem:
                raise ConfigError(f"sandbox: {problem}")
    return _parse(_merge(settings, user), home or Path.home())


def _merge(settings: dict[str, Any], user: Mapping[str, Any]) -> dict[str, Any]:
    merged = {**settings, **user}
    for name in ("container", "limits"):
        section = user.get(name) or {}
        _known(section, settings[name], name)
        merged[name] = {**settings[name], **section}
    roles = user.get("roles") or {}
    if not isinstance(roles, Mapping):
        raise ConfigError("sandbox: roles must be a mapping of role names")
    merged["roles"] = dict(settings["roles"])
    for name, role in roles.items():
        _known(role, ("workspace", "protected", "hosts", "limits"), f"role {name}")
        merged["roles"][name] = {**settings["roles"].get(name, {}), **role}
    return merged


def _known(value: Any, allowed: Any, where: str) -> None:
    if not isinstance(value, Mapping):
        raise ConfigError(f"sandbox: {where} must be a mapping")
    unknown = sorted(str(key) for key in value if key not in allowed)
    if unknown:
        raise ConfigError(
            f"sandbox: unknown key in {where}: {', '.join(unknown)}; known: {', '.join(allowed)}"
        )


def _parse(settings: Mapping[str, Any], home: Path) -> Config:
    backends = _texts(settings["backends"], "backends")
    if not backends or any(name not in BACKENDS for name in backends):
        raise ConfigError(f"sandbox: backends must list some of {', '.join(BACKENDS)}")
    container = settings["container"]
    image = container["image"]
    if image is not None and (not isinstance(image, str) or not image or image.startswith("-")):
        raise ConfigError("sandbox: container.image must be the name of an image, or null")
    return Config(
        minimum=parse_level(settings["minimum"]),
        backends=backends,
        container_image=image,
        container_programs=_texts(container["programs"], "container.programs"),
        toolchain=_paths(settings["toolchain"], "toolchain", home),
        hidden=_paths(settings["hidden"], "hidden", home),
        environment=_texts(settings["environment"], "environment"),
        roles={name: _role(name, role, settings["limits"]) for name, role in settings["roles"].items()},
    )


def _role(name: str, role: Mapping[str, Any], limits: Mapping[str, Any]) -> Role:
    where = f"roles.{name}"
    access = role.get("workspace")
    if access not in ("read", "write"):
        raise ConfigError(f"sandbox: {where}.workspace must be read or write, not {access!r}")
    protected = _texts(role.get("protected", []), f"{where}.protected")
    for path in protected:
        if Path(path).is_absolute() or ".." in Path(path).parts or not Path(path).parts:
            raise ConfigError(
                f"sandbox: {where}.protected must hold paths inside the workspace, not {path!r}"
            )
    hosts = _texts(role.get("hosts", []), f"{where}.hosts")
    for host in hosts:
        parse_host(host)
    own = role.get("limits") or {}
    _known(own, limits, f"{where}.limits")
    return Role(access == "write", protected, hosts, _limits({**limits, **own}))


def _limits(values: Mapping[str, Any]) -> Limits:
    parsed: dict[str, Any] = {
        "cpu": _number(values["cpu"], "cpu", {"": 1}),
        "time": _number(values["time"], "time", TIME_UNITS),
    }
    parsed |= {name: int(_number(values[name], name, SIZE_UNITS)) for name in SIZES}
    parsed |= {name: int(_number(values[name], name, {"": 1})) for name in COUNTS}
    for field in fields(Limits):
        if not parsed[field.name] and field.name not in MAY_BE_ZERO:
            raise ConfigError(f"sandbox: limits.{field.name} must be greater than zero")
    return Limits(**parsed)


def _number(value: Any, name: str, units: Mapping[str, int]) -> float:
    found = None if isinstance(value, bool) else re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]*)", str(value))
    if not found or found[2] not in units:
        known = ", ".join(unit for unit in units if unit) or "no unit"
        raise ConfigError(f"sandbox: limits.{name} must be a positive number ({known}), not {value!r}")
    amount = float(found[1]) * units[found[2]]
    if not math.isfinite(amount):
        raise ConfigError(f"sandbox: limits.{name} is too large")
    return amount


def _texts(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ConfigError(f"sandbox: {name} must be a list of texts")
    return tuple(value)


def _paths(value: Any, name: str, home: Path) -> tuple[Path, ...]:
    paths = tuple(home / item[2:] if item.startswith("~/") else Path(item) for item in _texts(value, name))
    if any(not path.root for path in paths):
        raise ConfigError(f"sandbox: {name} must hold absolute paths, or paths that start with ~/")
    return paths

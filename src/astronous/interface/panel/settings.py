"""What a person may change about the panel, checked. Reads no environment by itself."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml

DEFAULTS = Path(__file__).with_name("defaults.yaml")
LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class PanelSettings:
    host: str
    port: int
    hosts: tuple[str, ...]
    person: str
    stuck_after: float
    session: float
    path: tuple[str, ...]
    parked: frozenset[str]
    final_stages: frozenset[str]
    waits_for_person: frozenset[str]


def read_settings(path: Path, system_user: str) -> PanelSettings:
    """Merge the person's file over the packaged defaults.

    Raises:
        ConfigError: The file is malformed; the message names the key and a valid value.
    """
    given = read_yaml(path, {}) or {}
    if not isinstance(given, dict):
        raise ConfigError(f"{path} must be a mapping of settings")
    return parse_settings(given, system_user)


def parse_settings(given: Mapping[str, Any], system_user: str) -> PanelSettings:
    defaults = read_yaml(DEFAULTS)
    unknown = sorted(str(key) for key in given if key not in defaults)
    if unknown:
        raise ConfigError(f"panel: unknown key {', '.join(unknown)}; known: {', '.join(defaults)}")
    values = {**defaults, **given}
    host, port = _parse_listen(values["listen"])
    if host not in LOOPBACK and values["expose"] is not True:
        raise ConfigError(f"panel.listen: {host} is outside this computer; set `expose: true` if you mean it")
    person = values["person"] or system_user
    if not isinstance(person, str):
        raise ConfigError("panel.person: must be one name from `people` in astronous.yaml")
    return PanelSettings(
        host=host,
        port=port,
        hosts=_read_names(values, "hosts"),
        person=person,
        stuck_after=_parse_duration(values, "stuck_after"),
        session=_parse_duration(values, "session"),
        path=_read_names(values, "path"),
        parked=frozenset(_read_names(values, "parked")),
        final_stages=frozenset(_read_names(values, "final_stages")),
        waits_for_person=frozenset(_read_names(values, "waits_for_person")),
    )


def _parse_listen(value: Any) -> tuple[str, int]:
    host, _, port = str(value).rpartition(":")
    if not host or not port.isascii() or not port.isdigit() or int(port) > 65535:
        raise ConfigError(f"panel.listen: {value!r} must be <address>:<port>, for example 127.0.0.1:7411")
    return host.strip("[]"), int(port)


def _parse_duration(values: Mapping[str, Any], name: str) -> float:
    found = re.fullmatch(r"([1-9][0-9]{0,6})([smhd])", str(values[name]))
    if not found:
        raise ConfigError(f"panel.{name}: {values[name]!r} must be a duration such as 30m or 2h")
    return float(int(found[1]) * _UNITS[found[2]])


def _read_names(values: Mapping[str, Any], name: str) -> tuple[str, ...]:
    found = values[name]
    if not isinstance(found, list) or not all(isinstance(item, str) and item for item in found):
        raise ConfigError(f"panel.{name}: must be a list of names")
    return tuple(found)

"""Durations, sizes and amounts of resources as a person writes them."""

import re

from astronous.common.errors import ConfigError

_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_BYTES = {"KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
MEASURED_IN_BYTES = frozenset({"memory", "disk"})
"""Resources that need a unit: a bare `memory: 4` would mean four bytes, and every job would fit."""


def parse_duration(value: object) -> float:
    """Return seconds from `30s`, `5m`, `2h` or `1d`.

    Raises:
        ConfigError: The text is not a whole number followed by one of those units.
    """
    match = re.fullmatch(r"(\d+)([smhd])", str(value))
    if not match:
        raise ConfigError(f"must be a duration such as 30s, 5m, 2h or 1d, not {value!r}")
    return float(int(match[1]) * _SECONDS[match[2]])


def parse_percent(value: object) -> float:
    """Return 85.0 from `85%`.

    Raises:
        ConfigError: The text is not a number from 1 to 100 followed by `%`.
    """
    match = re.fullmatch(r"(\d+(?:\.\d+)?)%", str(value))
    if not match or not 1 <= float(match[1]) <= 100:
        raise ConfigError(f"must be a percentage from 1% to 100%, such as 85%, not {value!r}")
    return float(match[1])


def parse_size(value: object) -> int:
    """Return bytes from `512MB` or `4GB`; 1 KB is 1024 bytes.

    Raises:
        ConfigError: The text is not a whole number followed by KB, MB, GB or TB.
    """
    match = re.fullmatch(r"(\d+)([KMGT]B)", str(value))
    if not match:
        raise ConfigError(f"must be a size such as 512MB or 4GB, not {value!r}")
    return int(match[1]) * _BYTES[match[2]]


def parse_amount(resource: str, value: object) -> int:
    """Return how much of a resource: a whole number, or bytes when a size is written.

    Raises:
        ConfigError: It is neither, or `memory` and `disk` have no unit.
    """
    if isinstance(value, str) or resource in MEASURED_IN_BYTES:
        return parse_size(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"must be a whole number (0 or more) or a size such as 4GB, not {value!r}")
    return value

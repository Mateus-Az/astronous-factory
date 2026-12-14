"""Reads the notices configuration: bundled defaults, then the user's file, then explicit overrides. Decides nothing."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import ConfigError
from astronous.common.files import read_yaml
from astronous.common.paths import config_path
from astronous.observability.notices.channels import (
    DESKTOP_ARGV,
    Channel,
    CommandChannel,
    WebhookChannel,
    check_url,
)
from astronous.observability.notices.model import Person, QuietHours, Rules

BUNDLED_CONFIG = Path(__file__).with_name("defaults.yaml")
_CLOCK_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_INTEGERS = {"max_items": 1, "max_chars": 20, "max_level": 0, "max_deliveries": 1, "max_reasons": 1}
_SECONDS = ("group_window_s", "retry_s", "retry_max_s", "forget_after_s", "timeout_s")


@dataclass(frozen=True)
class Settings:
    rules: Rules
    people: Mapping[str, Person]
    channels: Mapping[str, Channel]
    max_reasons: int


def load_settings(
    environ: Mapping[str, str] = os.environ,
    overrides: Mapping[str, Any] | None = None,
    clock: Clock = system_clock,
) -> Settings:
    """Return the settings: bundled defaults, then `$ASTRONOUS_HOME/config/notices.yaml`, then `overrides`.

    Raises:
        ConfigError: A key is unknown, a value has the wrong shape, or a person names a channel that does not exist.
    """
    merged: dict[str, Any] = dict(read_yaml(BUNDLED_CONFIG, {}))
    user_file = config_path("notices", environ)
    user = read_yaml(user_file, {}) or {}
    if not isinstance(user, dict):
        raise ConfigError(f"notices: {user_file} must hold a mapping of settings")
    for layer in (user, overrides or {}):
        unknown = sorted(set(layer) - set(merged))
        if unknown:
            raise ConfigError(
                f"notices: unknown setting(s) {', '.join(unknown)}; see docs/modules/notices.md"
            )
        merged.update(layer)
    return _build(merged, environ, clock)


def _build(values: Mapping[str, Any], environ: Mapping[str, str], clock: Clock) -> Settings:
    numbers = {name: _integer(values[name], name, minimum) for name, minimum in _INTEGERS.items()}
    seconds = {name: _seconds(values[name], name) for name in _SECONDS}
    channels = _channels(values["channels"], seconds["timeout_s"], environ, clock)
    people = _people(values["people"], channels)
    default = values["default_person"]
    if default and default not in people:
        raise ConfigError(f"notices: `default_person` {default!r} is not in `people`")
    rules = Rules(
        seconds["group_window_s"], numbers["max_items"], numbers["max_chars"], numbers["max_level"],
        numbers["max_deliveries"], seconds["retry_s"], seconds["retry_max_s"], seconds["forget_after_s"], str(default),
    )  # fmt: skip
    return Settings(rules, people, channels, numbers["max_reasons"])


def _channels(raw: Any, timeout_s: float, environ: Mapping[str, str], clock: Clock) -> dict[str, Channel]:
    if not isinstance(raw, dict):
        raise ConfigError("notices: `channels` must map a name to a channel")
    return {str(name): _channel(str(name), entry, timeout_s, environ, clock) for name, entry in raw.items()}


def _channel(name: str, entry: Any, timeout_s: float, environ: Mapping[str, str], clock: Clock) -> Channel:
    if not isinstance(entry, dict):
        raise ConfigError(f"notices: channel {name} must be a mapping")
    kind = entry.get("type")
    wait = _seconds(entry.get("timeout_s", timeout_s), f"{name}.timeout_s")
    if kind == "command":
        return CommandChannel(name, _argv(name, entry.get("argv")), wait)
    if kind == "desktop":
        return CommandChannel(name, _argv(name, entry.get("argv", list(DESKTOP_ARGV))), wait)
    if kind == "webhook":
        url, secret_env = entry.get("url"), entry.get("secret_env")
        if not isinstance(url, str) or not isinstance(secret_env, str) or not secret_env:
            raise ConfigError(
                f"notices: webhook {name} needs `url` and `secret_env` (the name of the variable holding the secret)"
            )
        check_url(url)
        return WebhookChannel(name, url, secret_env, wait, environ, clock)
    raise ConfigError(f"notices: channel {name} has type {kind!r}; use `command`, `webhook` or `desktop`")


def _argv(name: str, raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw or not all(isinstance(item, str) and item for item in raw):
        raise ConfigError(f"notices: channel {name} needs `argv`, a list of strings (no shell)")
    return list(raw)


def _people(raw: Any, channels: Mapping[str, Channel]) -> dict[str, Person]:
    if not isinstance(raw, dict):
        raise ConfigError("notices: `people` must map a name to preferences")
    people = {str(name): _person(str(name), entry, channels) for name, entry in raw.items()}
    for person in people.values():
        if person.escalate_to and person.escalate_to not in people:
            raise ConfigError(
                f"notices: {person.name} escalates to {person.escalate_to!r}, who is not in `people`"
            )
    return people


def _person(name: str, entry: Any, channels: Mapping[str, Channel]) -> Person:
    if not isinstance(entry, dict):
        raise ConfigError(f"notices: person {name} must be a mapping")
    unknown = sorted(set(entry) - {"channels", "quiet", "escalate_to", "escalate_after_s"})
    wanted = entry.get("channels")
    if unknown or not isinstance(wanted, list) or not wanted or not set(wanted) <= set(channels):
        raise ConfigError(
            f"notices: person {name} needs `channels` naming defined channels, and no unknown keys {unknown}"
        )
    escalate_to = str(entry.get("escalate_to", ""))
    return Person(
        name,
        tuple(wanted),
        _quiet(name, entry.get("quiet")),
        escalate_to,
        _seconds(entry.get("escalate_after_s", 7200), f"{name}.escalate_after_s"),
    )


def _quiet(name: str, raw: Any) -> QuietHours | None:
    if raw is None:
        return None
    if (
        not isinstance(raw, dict)
        or set(raw) - {"start", "end", "utc_offset_minutes"}
        or "start" not in raw
        or "end" not in raw
    ):
        raise ConfigError(
            f"notices: quiet hours of {name} need `start` and `end` as HH:MM, and optionally `utc_offset_minutes`"
        )
    start, end = _minute(name, raw["start"]), _minute(name, raw["end"])
    offset = raw.get("utc_offset_minutes", 0)
    if start == end or isinstance(offset, bool) or not isinstance(offset, int) or not -840 <= offset <= 840:
        raise ConfigError(
            f"notices: quiet hours of {name} must differ at both ends and use an offset within 14 hours"
        )
    return QuietHours(start, end, offset)


def _minute(name: str, raw: Any) -> int:
    found = _CLOCK_TIME.fullmatch(raw) if isinstance(raw, str) else None
    if found is None:
        raise ConfigError(f"notices: quiet hours of {name}: {raw!r} is not a time as HH:MM")
    return int(found.group(1)) * 60 + int(found.group(2))


def _integer(value: Any, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"notices: `{name}` must be a whole number of at least {minimum}")
    return int(value)


def _seconds(value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or value != value
        or value < 0
        or value == float("inf")
    ):
        raise ConfigError(f"notices: `{name}` must be a number of zero or more")
    return float(value)

"""What an adapter is, as data: parses its declaration and fills the placeholders of a command.

It starts nothing and reads no file. A new kind of agent is a new declaration, never a change here.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from astronous.common.errors import AdapterError, ConfigError
from astronous.config.units import parse_duration

PLACEHOLDERS = frozenset({"model", "effort", "session", "account_home", "input_file", "variant", "memory"})
_PLACEHOLDER = re.compile(r"\{([A-Za-z_]+)\}")
"""A single word in braces, so an argument may still hold a piece of JSON."""
_KEYS = frozenset(
    {"start", "resume", "input", "environment", "events", "session", "ended", "quota", "login", "usage"}
    | {"silence", "first_output", "quota_reading", "allowed_commands"}
)
_SIGNAL_KEYS = {"event", "reset_field", "exit", "error_output", "pause"}
_READING_KEYS = {"command", "every", "windows"}
_WINDOW_KEYS = {"event", "used", "resets", "full", "length"}
_LEAST_PAUSE_S = 60.0
"""Between two questions about one account: the program usually asks its provider, which counts that too."""

Match = Mapping[str, Any]
"""Fields an event must have, each with this exact value. A dot goes into a nested object."""


class InputMode(StrEnum):
    STDIN = "stdin"
    FILE = "file"
    ARGUMENT = "argument"


@dataclass(frozen=True)
class PauseRule:
    """How a provider says "not now": a structured event, or an exit code together with its error output."""

    event: Match | None = None
    reset_field: str = ""
    exit_codes: tuple[int, ...] = ()
    error_output: str = ""
    pause_s: float | None = None
    """Used when the provider gives no reset time; None lasts until a person resumes the account."""


@dataclass(frozen=True)
class WindowRule:
    """Where an event, or the answer of the command, says how much of one quota window is used."""

    used: str
    resets: str = ""
    event: Match | None = None
    full: float = 100.0
    """What the provider writes when nothing is left: 100 for a percentage, 1 for a fraction."""
    length_s: float | None = None
    """From one renewal to the next; None when not declared."""


@dataclass(frozen=True)
class QuotaReadingRule:
    """How to learn how much of an account is used, before its provider refuses."""

    windows: Mapping[str, WindowRule]
    command: tuple[str, ...] = ()
    """Empty when only the events of the agents tell it."""
    every_s: float = 600.0


@dataclass(frozen=True)
class AdapterDefinition:
    name: str
    start: tuple[str, ...]
    resume: tuple[str, ...] = ()
    input: InputMode = InputMode.STDIN
    environment: Mapping[str, str] = field(default_factory=dict)
    has_events: bool = False
    session_field: str = ""
    ended: Match | None = None
    quota: PauseRule | None = None
    login: PauseRule | None = None
    quota_reading: QuotaReadingRule | None = None
    usage_event: Match | None = None
    usage_field: str = ""
    silence_s: float | None = None
    first_output_s: float | None = None
    """How long it may take to write its first byte; None leaves that to `silence_s`."""
    allowed_commands: tuple[str, ...] | None = None
    """The command prefixes the program's own allow-list or sandbox lets an agent run; None when it may run any."""


@dataclass(frozen=True)
class Step:
    name: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class Assignment:
    """One piece of work, already prepared: everything an adapter needs to start it."""

    directory: Path
    """Where the process runs."""
    input: str = ""
    session: str = ""
    model: str = ""
    effort: str = ""
    account_home: str = ""
    steps: tuple[Step, ...] = ()
    variants: tuple[str, ...] = ()
    memory: int = 0
    """Bytes; only used by `wrap`."""
    wrap: tuple[str, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)


def allows(allowed_commands: Sequence[str] | None, command: str) -> bool:
    """Tell whether an allow-list of command prefixes lets a command line run; None limits nothing."""
    return allowed_commands is None or any(
        f"{command} ".startswith(f"{entry} ") for entry in allowed_commands
    )


def parse_definition(name: str, settings: Mapping[str, Any]) -> AdapterDefinition:
    """Read one entry of `adapters`.

    Raises:
        ConfigError: Every problem found, one per line.
    """
    reader = _Reader(name, settings)
    definition = AdapterDefinition(
        name=name,
        start=reader.read("start", _command, ()),
        resume=reader.read("resume", _command, ()),
        input=reader.read("input", InputMode, InputMode.STDIN),
        environment=reader.read("environment", _texts_by_name, {}),
        has_events=reader.read("events", _event_format, False),
        session_field=reader.read("session", lambda value: _only(value, "field"), ""),
        ended=reader.read("ended", lambda value: _match(_only(value, "event")), None),
        quota=reader.read("quota", _quota_rule, None),
        login=reader.read("login", _pause_rule, None),
        quota_reading=reader.read("quota_reading", _quota_reading, None),
        usage_event=reader.read("usage", lambda value: _match(_usage(value)["event"]), None),
        usage_field=reader.read("usage", lambda value: str(_usage(value)["field"]), ""),
        silence_s=reader.read("silence", parse_duration, None),
        first_output_s=reader.read("first_output", parse_duration, None),
        allowed_commands=reader.read("allowed_commands", _prefixes, None),
    )
    problems = [*reader.problems, *_contradictions(definition)]
    if problems:
        lines = dict.fromkeys(f"adapters.{name}.{problem}" for problem in problems)
        raise ConfigError("\n".join(lines))
    return definition


def render(template: Sequence[str], values: Mapping[str, str]) -> tuple[str, ...]:
    """Fill the placeholders of a command. A value is inserted once and never read as a template or split.

    Raises:
        AdapterError: A placeholder has no value for this job.
    """

    def value(match: re.Match[str]) -> str:
        found = values.get(match[1], "")
        if not found:
            raise AdapterError(
                f"the command uses {{{match[1]}}} and this job has no value for it; set it or drop the argument"
            )
        return found

    return tuple(_PLACEHOLDER.sub(value, argument) for argument in template)


class _Reader:
    def __init__(self, name: str, settings: Mapping[str, Any]) -> None:
        self._settings: Mapping[str, Any] = settings if isinstance(settings, Mapping) else {}
        self.problems = [] if isinstance(settings, Mapping) else ["start: the adapter must be a mapping"]
        unknown = sorted(set(self._settings) - _KEYS)
        self.problems += [f"{key}: unknown key; known: {', '.join(sorted(_KEYS))}" for key in unknown]

    def read(self, key: str, parse: Callable[[Any], Any], default: Any) -> Any:
        if key not in self._settings:
            return default
        try:
            return parse(self._settings[key])
        except (ConfigError, ValueError) as error:
            self.problems.append(f"{key}: {error}")
            return default


def _command(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise ConfigError("must be a list of arguments, such as [agent-cli, run]; no shell reads it")
    _require_known_placeholders(value)
    return tuple(value)


def _prefixes(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ConfigError(
            "must be a list of command prefixes, such as [git, npm run]; [] when it may run none"
        )
    return tuple(item.strip() for item in value)


def _texts_by_name(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        raise ConfigError("must map names of variables to texts")
    _require_known_placeholders(value.values())
    return dict(value)


def _require_known_placeholders(texts: Any) -> None:
    unknown = sorted({name for text in texts for name in _PLACEHOLDER.findall(text)} - PLACEHOLDERS)
    if unknown:
        raise ConfigError(f"unknown placeholder {unknown[0]!r}; known: {', '.join(sorted(PLACEHOLDERS))}")


def _event_format(value: Any) -> bool:
    if value not in ("json_lines", "none"):
        raise ConfigError("must be json_lines or none")
    return bool(value == "json_lines")


def _only(value: Any, key: str) -> Any:
    if not isinstance(value, dict) or set(value) != {key} or not value[key]:
        raise ConfigError(f"must be a mapping with only `{key}`")
    return value[key]


def _usage(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, dict) or set(value) != {"event", "field"}:
        raise ConfigError("must be a mapping with `event` and `field`")
    return value


def _match(value: Any) -> Match:
    if not isinstance(value, dict) or not value:
        raise ConfigError("`event` must map fields to the values they must have")
    return dict(value)


def _pause_rule(value: Any) -> PauseRule:
    if not isinstance(value, dict) or set(value) - _SIGNAL_KEYS:
        raise ConfigError(f"must be a mapping with some of: {', '.join(sorted(_SIGNAL_KEYS))}")
    codes = value.get("exit", [])
    if not isinstance(codes, list) or not all(type(code) is int and code > 0 for code in codes):
        raise ConfigError("`exit` must be a list of exit codes above 0")
    rule = PauseRule(
        event=_match(value["event"]) if "event" in value else None,
        reset_field=str(value.get("reset_field", "")),
        exit_codes=tuple(codes),
        error_output=str(value.get("error_output", "")),
        pause_s=parse_duration(value["pause"]) if "pause" in value else None,
    )
    # Either half alone would let an agent that only writes about limits pause its account.
    if bool(rule.exit_codes) != bool(rule.error_output):
        raise ConfigError("`exit` and `error_output` only count together; give both")
    if rule.event is None and not rule.exit_codes:
        raise ConfigError("needs `event`, or `exit` with `error_output`")
    return rule


def _quota_rule(value: Any) -> PauseRule:
    rule = _pause_rule(value)
    if rule.pause_s is None:
        raise ConfigError("needs `pause`, used when the provider gives no reset time")
    return rule


def _quota_reading(value: Any) -> QuotaReadingRule:
    if not isinstance(value, dict) or set(value) - _READING_KEYS:
        raise ConfigError(f"must be a mapping with some of: {', '.join(sorted(_READING_KEYS))}")
    windows = value.get("windows")
    if not isinstance(windows, dict) or not windows:
        raise ConfigError(
            "needs `windows`, such as {week: {used: weekly.used_percent, resets: weekly.resets_at}}"
        )
    every_s = parse_duration(value.get("every", "10m"))
    if every_s < _LEAST_PAUSE_S:
        raise ConfigError("`every` must be 1m or more")
    command = _command(value["command"]) if "command" in value else ()
    if {name for argument in command for name in _PLACEHOLDER.findall(argument)} - {"account_home"}:
        raise ConfigError("`command` may only use the placeholder {account_home}")
    return QuotaReadingRule(
        {str(name): _window(name, rule) for name, rule in windows.items()}, command, every_s
    )


def _window(name: Any, value: Any) -> WindowRule:
    if not isinstance(value, dict) or set(value) - _WINDOW_KEYS or not isinstance(value.get("used"), str):
        raise ConfigError(
            f"window {name} needs `used`, the field with the used share, "
            "and may have: event, full, length, resets"
        )
    full = value.get("full", 100)
    if type(full) not in (int, float) or not full > 0:
        raise ConfigError(f"`full` of window {name} must be a number above 0, such as 1 for a fraction")
    event = _match(value["event"]) if "event" in value else None
    length_s = parse_duration(value["length"]) if "length" in value else None
    if length_s == 0:
        raise ConfigError(f"`length` of window {name} must be above zero, such as 7d")
    return WindowRule(value["used"], str(value.get("resets", "")), event, float(full), length_s)


def _contradictions(definition: AdapterDefinition) -> list[str]:
    problems = []
    if not definition.start:
        problems.append("start: is required")
    uses_file = any("{input_file}" in argument for argument in definition.start)
    if uses_file != (definition.input is InputMode.FILE):
        problems.append("input: `file` and the placeholder {input_file} in `start` go together")
    if definition.resume and not definition.session_field:
        problems.append("resume: needs `session`, or there is never a session to resume")
    rules = (definition.quota, definition.login)
    reading = definition.quota_reading
    reads_events = (
        definition.session_field
        or definition.ended
        or definition.usage_event
        or (reading and not reading.command)
    )
    if not definition.has_events and (reads_events or any(rule and rule.event for rule in rules)):
        problems.append("events: must be json_lines, because another key reads events")
    return problems

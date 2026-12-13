"""Reads a flow from YAML and refuses wrong keys and values. `flow_checks` refuses one that contradicts itself."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import fields
from typing import Any, TypeVar

import yaml

from astronous.common.errors import ConfigError
from astronous.engine.actions import ActionKind
from astronous.engine.facts import Binding, Condition, FactDefinition, JsonValue, Operator, ValueType
from astronous.engine.flow import WATCHING, Flow, Limits, Rule, Stage, SubjectFlow

_DURATION = re.compile(r"(\d+)([smhd])")
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_DURATIONS = {
    "deadline",
    "after",
    "valid_for",
    "retry_first",
    "retry_max",
    "lease_grace",
    "recheck",
    "fast_failure",
}
_SUBJECT_KINDS = ("request", "batch")
_Parsed = TypeVar("_Parsed")


class _Loader(yaml.SafeLoader):
    """Refuses a repeated key. YAML keeps the last one in silence, and an automatic merge may repeat a stage."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[str] = set()
        for key, _ in node.value:
            if key.value in seen:
                raise yaml.MarkedYAMLError(problem=f"{key.value} is repeated", problem_mark=key.start_mark)
            if isinstance(key, yaml.ScalarNode):
                seen.add(key.value)
        return super().construct_mapping(node, deep)


def parse_flow(source: str) -> Flow:
    """Read a flow. Call `flow_checks.check_flow` before using one that somebody edited.

    Raises:
        ConfigError: The text is not YAML, a key is unknown, or a value has the wrong form.
    """
    try:
        content = yaml.load(source, _Loader)  # a SafeLoader
    except yaml.YAMLError as error:
        raise ConfigError(f"flow: not valid YAML: {error}") from error
    known = ("version", "limits", "people", "facts", "watch", *_SUBJECT_KINDS)
    content = _mapping(content, "flow", known)
    if content.get("version") != 1:
        raise ConfigError("flow.version must be 1")
    subjects = {kind: _parse_subject(kind, content.get(kind)) for kind in _SUBJECT_KINDS}
    for kind, rules in _mapping(content.get("watch", {}), "watch").items():
        if kind in subjects:
            raise ConfigError(f"watch.{kind}: {kind} has its own stages and cannot be watched")
        subjects[kind] = _parse_watch(kind, rules)
    return Flow(
        limits=_build(Limits, "limits", content.get("limits")),
        people=_parse_people(content.get("people", {})),
        facts={
            name: _parse_fact(name, item) for name, item in _mapping(content.get("facts"), "facts").items()
        },
        subjects=subjects,
        source=source,
    )


def _parse_people(value: Any) -> dict[str, tuple[str, ...]]:
    return {
        purpose: _names(names, f"people.{purpose}") for purpose, names in _mapping(value, "people").items()
    }


def _parse_fact(name: str, value: Any) -> FactDefinition:
    where = f"facts.{name}"
    values = {**_mapping(value, where), "name": name}
    return _build(
        FactDefinition,
        where,
        values,
        type=_choice(ValueType, values.get("type"), f"{where}.type"),
        values=_names(values.get("values", []), f"{where}.values"),
        bound=_choice(Binding, values["bound"], f"{where}.bound") if "bound" in values else None,
    )


def _parse_subject(kind: str, value: Any) -> SubjectFlow:
    content = _mapping(value, kind)
    stages = {
        name: _parse_stage(f"{kind}.{name}", name, item)
        for name, item in _mapping(content.get("stages"), f"{kind}.stages").items()
    }
    always = _rules(content.get("always", []), f"{kind}.always")
    return _build(SubjectFlow, kind, {**content, "kind": kind}, stages=stages, always=always)


def _parse_watch(kind: str, rules: Any) -> SubjectFlow:
    stage = Stage(WATCHING, _rules(rules, f"watch.{kind}"))
    return SubjectFlow(kind, {WATCHING: stage})


def _parse_stage(where: str, name: str, value: Any) -> Stage:
    content = {**_mapping(value, where), "name": name}
    rules = {key: _rules(content.get(key, []), f"{where}.{key}") for key in ("rules", "notices")}
    return _build(Stage, where, content, **rules)


def _rules(value: Any, where: str) -> tuple[Rule, ...]:
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list of rules")
    return tuple(_parse_rule(item, f"{where}[{position}]") for position, item in enumerate(value))


def _parse_rule(value: Any, where: str) -> Rule:
    content = dict(_mapping(value, where))
    where = f"{where} ({content.get('id', 'no id')})"
    excluded = _names(content.pop("except", []), f"{where}.except")
    conditions = content.get("when", [])
    if not isinstance(conditions, list):
        raise ConfigError(f"{where}.when must be a list of conditions")
    return _build(
        Rule,
        where,
        content,
        when=tuple(_parse_condition(item, where) for item in conditions),
        do=_choice(ActionKind, content["do"], f"{where}.do") if "do" in content else None,
        excluded=excluded,
    )


def _parse_condition(value: Any, where: str) -> Condition:
    if not isinstance(value, list) or len(value) not in (2, 3) or not isinstance(value[0], str):
        raise ConfigError(
            f"{where}: a condition is [fact, operator, literal] or [fact, absent], not {value!r}"
        )
    chosen = _choice(Operator, value[1], where)
    if (chosen is Operator.ABSENT) != (len(value) == 2):
        raise ConfigError(f"{where}: `absent` takes no literal and every other operator takes one: {value!r}")
    literal: JsonValue = value[2] if len(value) == 3 else None
    return Condition(value[0], chosen, literal)


def _build(kind: type[_Parsed], where: str, value: Any, **parsed: Any) -> _Parsed:
    """Create a dataclass from a mapping, checking its keys and its plain values."""
    annotations = {item.name: item.type for item in fields(kind)}  # type: ignore[arg-type]
    content = _mapping(value, where, annotations)
    plain = {
        key: _plain(item, annotations[key], key, f"{where}.{key}")
        for key, item in content.items()
        if key not in parsed
    }
    try:
        return kind(**plain, **parsed)
    except TypeError as error:
        raise ConfigError(f"{where}: {str(error).partition('__init__() ')[2]}") from error


def _plain(value: Any, expected: Any, key: str, where: str) -> Any:
    if key in _DURATIONS:
        return _duration(value, where)
    if expected is int and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
        raise ConfigError(f"{where} must be a whole number, 0 or more")
    if not isinstance(value, expected):
        raise ConfigError(f"{where} must be a {expected.__name__}, not {value!r}")
    return value


def _duration(value: Any, where: str) -> float:
    match = _DURATION.fullmatch(str(value))
    if not match:
        raise ConfigError(f"{where} must be a duration such as 90s, 30m, 4h or 2d, not {value!r}")
    return int(match[1]) * float(_SECONDS[match[2]])


def _mapping(value: Any, where: str, known: Iterable[str] = ()) -> Mapping[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ConfigError(f"{where} must be a mapping of names to values")
    unknown = sorted(set(value) - set(known)) if known else []
    if unknown:
        raise ConfigError(f"{where}: unknown key {', '.join(unknown)}")
    return value


def _names(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ConfigError(f"{where} must be a list of names")
    return tuple(value)


_Choice = TypeVar("_Choice", ValueType, Binding, Operator, ActionKind)


def _choice(kind: type[_Choice], value: Any, where: str) -> _Choice:
    try:
        return kind(value)
    except ValueError as error:
        raise ConfigError(f"{where}: {value!r} is not one of {', '.join(kind)}") from error

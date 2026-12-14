"""Builds each declared flow from the packaged one, another flow or a file, and the changes written over it.

The engine decides what a valid flow is; this module only assembles the text and reports on which line it was declared.
"""

import copy
from collections.abc import Mapping, Sequence
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import ConfigError
from astronous.config.problems import unknown
from astronous.config.reader import Reader
from astronous.engine.flow import DEFAULT_FLOW, Flow
from astronous.engine.flow_checks import check_flow, check_moves
from astronous.engine.flow_parser import parse_flow
from astronous.engine.state.settings import Settings

STANDARD = "standard"
BUILT_IN_FLOWS: Mapping[str, Path] = {STANDARD: DEFAULT_FLOW}
_SOURCES = ("builtin", "extends", "file")

People = Mapping[str, Sequence[str]]


class FlowBuilder:
    """Builds the flows of one configuration. `standard` exists even when the file does not mention it."""

    def __init__(self, section: Reader, folder: Path, people: People, moves: Settings | None) -> None:
        self._section = section
        self._entries = dict(section.children())
        self._folder = folder
        self._people = people
        self._moves = moves
        """Moves the request state allows; None when its own settings are wrong, which is reported elsewhere."""

    def build(self) -> dict[str, Flow]:
        flows = {name: self._build_one(name) for name in self._entries}
        if STANDARD not in flows:
            flows[STANDARD] = self._build_standard()
        return {name: flow for name, flow in flows.items() if flow is not None}

    def names(self) -> tuple[str, ...]:
        return (*self._entries, STANDARD)

    def _build_one(self, name: str) -> Flow | None:
        entry = self._entries[name]
        try:
            return self._finish(self._content(name, ()))
        except ConfigError as error:
            entry.refuse("", str(error))
        finally:
            entry.close()
        return None

    def _build_standard(self) -> Flow | None:
        try:
            return self._finish(_read_built_in(STANDARD))
        except ConfigError as error:
            self._section.refuse(STANDARD, str(error))
        return None

    def _finish(self, content: Mapping[str, Any]) -> Flow:
        people = {purpose: list(names) for purpose, names in self._people.items()}
        merged = {**content, "people": {**content.get("people", {}), **people}}
        flow = _parse(yaml.safe_dump(merged, sort_keys=True, allow_unicode=True))
        check_flow(flow)
        if self._moves is not None:
            check_moves(flow, self._moves)
        return flow

    def _content(self, name: str, children: tuple[str, ...]) -> dict[str, Any]:
        if name in children:
            raise ConfigError(f"{' -> '.join((*children, name))} is a circle")
        entry = self._entries[name]
        limits, stages = entry.child("limits").plain(), entry.child("stages").plain()
        content = copy.deepcopy(self._source(name, entry, children))
        _lay_over(content, "limits", limits)
        for path, changes in stages.items():
            _change_stage(content, path, changes)
        return content

    def _source(self, name: str, entry: Reader, children: tuple[str, ...]) -> dict[str, Any]:
        given = {key: entry.text(key) for key in _SOURCES if entry.has(key)}
        if len(given) != 1:
            raise ConfigError(f"needs exactly one of {', '.join(_SOURCES)}")
        ((kind, value),) = given.items()
        if kind == "file":
            return _read(self._folder / value)
        if kind == "builtin":
            if value not in BUILT_IN_FLOWS:
                raise ConfigError(unknown("built-in flow", value, BUILT_IN_FLOWS))
            return _read_built_in(value)
        if value in self._entries:
            return self._content(value, (*children, name))
        if value in BUILT_IN_FLOWS:
            return _read_built_in(value)
        raise ConfigError(unknown("flow", value, self.names()))


_parse = lru_cache(maxsize=64)(parse_flow)
"""A flow is immutable and parsing it is the slow part of a load, so a reload pays only for the flows that changed."""


@cache
def _read_built_in(name: str) -> dict[str, Any]:
    return _read(BUILT_IN_FLOWS[name])


def _read(path: Path) -> dict[str, Any]:
    try:
        content = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"{path} cannot be read: {error.strerror}") from error
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from error
    if not isinstance(content, dict):
        raise ConfigError(f"{path} must hold a flow; see the packaged {DEFAULT_FLOW.name}")
    return content


def _change_stage(content: dict[str, Any], path: str, changes: Any) -> None:
    kind, _, stage = path.partition(".")
    stages = content.get(kind, {}).get("stages", {}) if isinstance(content.get(kind), dict) else {}
    if stage not in stages:
        known = [
            f"{kind}.{name}"
            for kind in ("request", "batch")
            for name in content.get(kind, {}).get("stages", {})
        ]
        raise ConfigError(f"stages: {unknown('stage', path, known)}")
    if not isinstance(changes, dict):
        raise ConfigError(f"stages.{path} must be a mapping, such as {{deadline: 2h}}")
    _lay_over(stages, stage, changes)


def _lay_over(content: dict[str, Any], key: str, changes: Mapping[str, Any]) -> None:
    content[key] = {**(content.get(key) or {}), **changes}

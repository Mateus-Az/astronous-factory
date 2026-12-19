"""Turns a tool call found in a hook payload or an agent log into a guard event. Pure; the key names are configuration."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from astronous.safety.guard.model import ACTION_COMMAND
from astronous.safety.guard.policy import Keys, Policy


def event_from_tool_call(call: Mapping[str, Any], keys: Keys, policy: Policy) -> dict[str, str] | None:
    """Return `{"action", "command" | "path", ...}` for a call to a mapped tool, or `None` for any other tool."""
    tool, arguments = call.get(keys.tool), call.get(keys.input)
    binding = policy.tool_map.get(tool) if isinstance(tool, str) else None
    if binding is None or not isinstance(arguments, Mapping):
        return None
    value = arguments.get(binding.field)
    if not isinstance(value, str) or not value:
        return None
    event = {"action": binding.action, "command" if binding.action == ACTION_COMMAND else "path": value}
    directory = call.get(keys.directory) if keys.directory else None
    if isinstance(directory, str) and directory:
        event["current_dir"] = directory
    return event


def events_from_log(lines: Iterable[str], policy: Policy) -> Iterator[tuple[int, dict[str, str]]]:
    """Yield `(line number, event)` for each action in a log.

    A line is a bare command, or a JSON record searched for tool calls. A record seen twice by `id` counts once, and a
    line cut off at the end of the log is skipped.
    """
    seen: set[str] = set()
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line[0] not in "{[":
            yield number, {"action": ACTION_COMMAND, "command": line}
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        for event in _walk(record, policy, seen):
            yield number, event


def _walk(record: object, policy: Policy, seen: set[str]) -> Iterator[dict[str, str]]:
    """Visit the record in reading order. A loop, not recursion: a log may nest deeper than the interpreter allows."""
    pending = [record]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending += reversed(node)
        elif isinstance(node, dict):
            event = _record_event(node, policy, seen)
            if event:
                yield event
            else:
                pending += reversed(node.values())


def _record_event(node: Mapping[str, Any], policy: Policy, seen: set[str]) -> dict[str, str] | None:
    event = event_from_tool_call(node, policy.log_keys, policy)
    command = node.get("command")
    if (
        event is None
        and node.get("type") in policy.log_command_record_types
        and isinstance(command, str)
        and command
    ):
        event = {"action": ACTION_COMMAND, "command": command}
    identifier = node.get("id")
    if event is None or not isinstance(identifier, str):
        return event
    if identifier in seen:
        return None
    seen.add(identifier)
    return event

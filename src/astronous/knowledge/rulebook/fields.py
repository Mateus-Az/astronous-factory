"""Turns the options of `add` and `edit` into the fields of a rule file."""

import argparse
from typing import Any

from astronous.common.commands import split_command
from astronous.knowledge.rulebook.model import CHECK_KINDS, DIMENSIONS, RulebookError
from astronous.knowledge.rulebook.suggest import suggest


def rule_fields(options: argparse.Namespace) -> dict[str, Any]:
    """Return the fields given as options, as they are written in a file. An empty value removes one."""
    fields: dict[str, Any] = {}
    for name in (*DIMENSIONS, "forbid_path"):
        values = getattr(options, name)
        if values is not None:
            kept = [value for value in values if value]
            fields[name] = (kept[0] if len(kept) == 1 else kept) or None
    for name in ("topic", "forbid", "require", "max_size", "timeout"):
        value = getattr(options, name)
        if value is not None:
            fields[name] = value or None
    if options.timeout:
        fields["timeout"] = _seconds(options.timeout)
    if options.command_check:
        fields["command"] = _arguments(options.command_check)
    return fields


def found_check(text: str) -> dict[str, Any]:
    found = suggest(text)
    if found is None:
        raise RulebookError(
            "no check was found in the sentence; put the exact code between `backquotes`, or say what to block with "
            + ", ".join(f"--{kind.replace('_', '-')}" for kind in CHECK_KINDS)
        )
    return {found.kind: _arguments(found.value) if found.kind == "command" else found.value}


def _arguments(written: str) -> list[str]:
    """Split a command as a shell would, and refuse what only a shell could do."""
    try:
        arguments = split_command(written)
    except ValueError as error:
        raise RulebookError(f"the command cannot be split into arguments: {error}") from error
    operators = [one for one in arguments if one.strip("|&;<>") == "" or "$(" in one or "`" in one]
    if operators:
        raise RulebookError(
            f"no shell reads the command, so {operators[0]!r} does not work; put it in a script"
        )
    return arguments


def _seconds(written: str) -> float:
    try:
        value = float(written)
    except ValueError as error:
        raise RulebookError(f"--timeout is a number of seconds, not {written!r}") from error
    return int(value) if value.is_integer() else value

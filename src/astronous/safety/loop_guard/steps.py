"""Reduces an event to a step: the signatures and flags the rules need."""

import json
from typing import Any

from astronous.safety.loop_guard.config import Config
from astronous.safety.loop_guard.model import Event, Step
from astronous.safety.loop_guard.signature import error_signature, normalize, signature

LABEL_CHARS = 80
WAITING_OUTPUT_CHARS = 300


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)


def _command(arguments: Any, config: Config) -> str:
    if isinstance(arguments, dict):
        for key in config.command_keys:
            command = arguments.get(key)
            if isinstance(command, str):
                return command.strip()
    return _text(arguments).strip()


def _error_text(event: Event, result: str) -> str:
    if event.error:
        return event.error
    if event.exit_code not in (None, 0):
        return result or f"exit code {event.exit_code}"
    return ""


def make_step(event: Event, config: Config, now: float) -> Step:
    """Describe one finished call. `now` stamps the step when the event carries no time."""
    tool = event.tool.lower()
    shell = tool in config.shell_tools
    command = _command(event.arguments, config)
    result, error = _text(event.result), _error_text(event, _text(event.result))
    writes = event.writes
    if writes is None:
        writes = tool in config.write_tools or (shell and bool(config.write_command.search(command)))
    read_tool = tool in config.read_tools
    harmless_command = shell and bool(config.read_command.match(command))
    waiting = event.waiting or (
        shell
        and bool(
            config.waiting_command.search(command)
            or config.waiting_output.search(result[:WAITING_OUTPUT_CHARS])
        )
    )
    outcome = result or error
    return Step(
        call=signature([tool, normalize(command, config), event.work_dir]),
        result=signature(normalize(outcome, config)) if outcome else None,
        error=error_signature(error, config) if error else None,
        writes=writes,
        read_tool=read_tool,
        neutral=writes or read_tool or harmless_command,
        waiting=waiting,
        at=event.at or now,
        # A command may carry bytes that are not text; the label goes to files and messages.
        label=command[:LABEL_CHARS].encode("utf-8", "replace").decode("utf-8"),
    )

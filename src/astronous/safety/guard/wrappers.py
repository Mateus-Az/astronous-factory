"""Finds the command that really runs behind assignments and wrapper commands such as `env`, `sudo` or `timeout`."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Sequence

_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")
_CONTROL_WORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}"})
_WRAPPERS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "-C", "-S"}),
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-U"}),
    "nice": frozenset({"-n"}),
    "ionice": frozenset({"-c", "-n", "-p"}),
    "time": frozenset({"-f", "-o"}),
    "timeout": frozenset({"-s", "-k"}),
    "xargs": frozenset({"-n", "-I", "-P", "-d", "-L", "-s", "-E", "-a"}),
    "nohup": frozenset(),
    "command": frozenset(),
    "exec": frozenset({"-a"}),
    "setsid": frozenset(),
    "builtin": frozenset(),
}
"""Wrapper name -> options that take a value. Any other option is a lone flag."""


def unwrap(words: Sequence[str]) -> list[str]:
    """Return the words of the command that actually runs, or an empty list if nothing runs.

    `command -v name` only looks a command up, so it runs nothing.
    """
    current = list(words)
    while True:
        while current and (_ASSIGNMENT.match(current[0]) or current[0] in _CONTROL_WORDS):
            current = current[1:]
        if not current:
            return current
        name = posixpath.basename(current[0])
        if name not in _WRAPPERS:
            return current
        if name == "command" and ("-v" in current[1:3] or "-V" in current[1:3]):
            return []
        current = current[_wrapped_command_index(name, current) :]


def _wrapped_command_index(name: str, words: Sequence[str]) -> int:
    expects_duration = name == "timeout"
    index = 1
    while index < len(words):
        word = words[index]
        if word == "--":
            return index + 1
        if word.startswith("-") and len(word) > 1:
            index += 2 if word in _WRAPPERS[name] else 1
        elif name == "env" and _ASSIGNMENT.match(word):
            index += 1
        elif expects_duration:
            expects_duration = False
            index += 1
        else:
            break
    return index

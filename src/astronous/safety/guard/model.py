"""Values that cross the guard boundary: the event to judge, the violation found and the decision.

Holds data and validation of the event; it decides nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from astronous.common.errors import AstronousError

ACTION_COMMAND, ACTION_READ, ACTION_WRITE, ACTION_SEARCH = "command", "read", "write", "search"
ACTIONS = (ACTION_COMMAND, ACTION_READ, ACTION_WRITE, ACTION_SEARCH)

RULE_ROLE, RULE_CREDENTIAL, RULE_PROCESS, RULE_RESOURCE = "role", "credential", "process", "resource"
RULE_GIT, RULE_REMOVAL, RULE_WRITE = "git", "removal", "write"
PRECEDENCE = (RULE_ROLE, RULE_CREDENTIAL, RULE_PROCESS, RULE_RESOURCE, RULE_GIT, RULE_REMOVAL, RULE_WRITE)
"""Rules in the order they win: the first violation in this order is the one reported."""

_NOT_IN_A_PATH = re.compile("[\ud800-\udfff]")


class InvalidEventError(AstronousError):
    """The event to judge is not an object with the documented fields."""


@dataclass(frozen=True)
class Scope:
    """Where a task may change things. Empty fields mean "not declared", which removes that limit."""

    worktree: str = ""
    delivery: str = ""
    allowed_branch: str = ""
    temporary: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> Scope:
        return cls(
            worktree=_text(data, "worktree"),
            delivery=_text(data, "delivery"),
            allowed_branch=_text(data, "allowed_branch"),
            temporary=_texts(data, "temporary"),
        )


@dataclass(frozen=True)
class Event:
    """One action an agent is about to take."""

    action: str
    command: str = ""
    path: str = ""
    current_dir: str = ""
    current_branch: str = ""
    role: str = "builder"
    task: str = ""
    scope: Scope = field(default_factory=Scope)
    environment: Mapping[str, str] | None = None

    @classmethod
    def from_mapping(cls, data: object) -> Event:
        """Build an event from decoded JSON.

        Raises:
            InvalidEventError: `data` is not an object, or a field has the wrong type or an unknown action.
        """
        if not isinstance(data, Mapping):
            raise InvalidEventError("the event must be a JSON object; send fields such as action and command")
        command = _text(data, "command")
        action = _text(data, "action") or (ACTION_COMMAND if command else ACTION_READ)
        if action not in ACTIONS:
            raise InvalidEventError(f"unknown action {action!r}; use one of {', '.join(ACTIONS)}")
        scope = data.get("scope") or {}
        if not isinstance(scope, Mapping):
            raise InvalidEventError("scope must be an object")
        environment = data.get("environment")
        if environment is not None and not isinstance(environment, Mapping):
            raise InvalidEventError("environment must be an object of text values")
        return cls(
            action=action,
            command=command,
            path=_text(data, "path"),
            current_dir=_text(data, "current_dir"),
            current_branch=_text(data, "current_branch"),
            role=_text(data, "role") or "builder",
            task=_text(data, "task"),
            scope=Scope.from_mapping(scope),
            environment={str(key): _clean(str(value)) for key, value in environment.items()}
            if environment is not None
            else None,
        )


@dataclass(frozen=True)
class Violation:
    """A broken rule. `target` and `reason` never carry the content of a secret."""

    rule: str
    target: str
    reason: str
    alternative: str


@dataclass(frozen=True)
class Decision:
    """The verdict for one event. `observed` holds violations of rules in observe mode (allowed, but logged)."""

    allowed: bool
    violation: Violation | None = None
    observed: tuple[Violation, ...] = ()
    reason: str = ""
    insistent: bool = False
    internal_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        found = self.violation
        result: dict[str, Any] = {
            "decision": "allow" if self.allowed else "deny",
            "rule": found.rule if found else None,
            "target": found.target if found else None,
            "reason": found.reason if found else self.reason,
            "alternative": found.alternative if found else "",
            "internal_error": self.internal_error,
        }
        if self.observed:
            result["warning"] = "observe mode: " + ", ".join(sorted({item.rule for item in self.observed}))
        if self.insistent:
            result["insistent"] = True
        return result


def _text(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidEventError(f"{key} must be text")
    return _clean(value)


def _clean(value: str) -> str:
    """Replace what no real path or command can hold but JSON can: it would break the file system calls and the log."""
    return _NOT_IN_A_PATH.sub("\N{REPLACEMENT CHARACTER}", value.replace("\0", ""))


def _texts(data: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = data.get(key) or []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise InvalidEventError(f"{key} must be a list of text")
    return tuple(_clean(item) for item in value)

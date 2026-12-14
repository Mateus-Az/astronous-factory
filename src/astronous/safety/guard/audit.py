"""After-the-fact audit: replays the actions in an agent log through the guard and reports what would have been denied.

It is for agents that run without a pre-execution hook. It judges and reports; it never records denials.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from astronous.safety.guard import store
from astronous.safety.guard.runtime import Guard
from astronous.safety.guard.toolcalls import events_from_log


@dataclass(frozen=True)
class Infraction:
    line: int
    action: str
    rule: str


@dataclass(frozen=True)
class AuditReport:
    actions: int
    infractions: tuple[Infraction, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "actions": self.actions,
            "infractions": [
                {"line": item.line, "action": item.action, "rule": item.rule} for item in self.infractions
            ],
        }


def audit_log(lines: Iterable[str], guard: Guard, base_event: Mapping[str, Any]) -> AuditReport:
    """Judge each action of the log. `base_event` carries what the log lacks: task, scope, role, directory."""
    infractions: list[Infraction] = []
    total = 0
    policy = guard.policy()
    for number, event in events_from_log(lines, policy):
        total += 1
        decision = guard.judge({**base_event, **event})
        if not decision.allowed and decision.violation:
            summary = store.short(event.get("command") or event.get("path", ""))
            infractions.append(Infraction(number, summary, decision.violation.rule))
    return AuditReport(total, tuple(infractions))

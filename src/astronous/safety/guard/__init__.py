"""Blocks a forbidden command or write before it runs, with the reason and a safe alternative.

The rules are configuration; the verdict is code. It judges the text of an action statically: it never runs it, never calls
the network and never asks a model.
"""

from astronous.safety.guard.audit import AuditReport, audit_log
from astronous.safety.guard.cli import main
from astronous.safety.guard.engine import evaluate
from astronous.safety.guard.model import Decision, Event, InvalidEventError, Scope, Violation
from astronous.safety.guard.policy import Policy, build_policy, load_policy
from astronous.safety.guard.runtime import Guard

__all__ = [
    "AuditReport",
    "Decision",
    "Event",
    "Guard",
    "InvalidEventError",
    "Policy",
    "Scope",
    "Violation",
    "audit_log",
    "build_policy",
    "evaluate",
    "load_policy",
    "main",
]

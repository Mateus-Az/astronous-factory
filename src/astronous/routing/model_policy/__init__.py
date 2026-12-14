"""Chooses provider, account, model and effort per task from measured results and owner rules.

Public surface: `choose` with `Request`, `Policy` loading, history reading and recording, and `main`.
"""

from astronous.routing.model_policy.availability import Account, Availability, load_availability
from astronous.routing.model_policy.chooser import Decision, DiffSummary, Request, choose
from astronous.routing.model_policy.cli import main
from astronous.routing.model_policy.history import Outcome, append_outcome, group_outcomes, read_history
from astronous.routing.model_policy.policy import Policy, load_policy, parse_policy

__all__ = [
    "Account",
    "Availability",
    "Decision",
    "DiffSummary",
    "Outcome",
    "Policy",
    "Request",
    "append_outcome",
    "choose",
    "group_outcomes",
    "load_availability",
    "load_policy",
    "main",
    "parse_policy",
    "read_history",
]

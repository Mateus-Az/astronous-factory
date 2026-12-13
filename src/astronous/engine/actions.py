"""What the engine may order, and what comes back. The list of kinds is closed: a new gate, provider or machine is
a job, an offer or an adapter in configuration. Executes nothing.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from astronous.engine.facts import JsonValue


class ActionKind(StrEnum):
    MOVE = "move"
    START_AGENT = "start_agent"
    RUN = "run"
    MERGE = "merge"
    CLEAN_UP = "clean_up"
    STOP_WORK = "stop_work"
    CLOSE_WORK = "close_work"
    CREATE_BATCH = "create_batch"
    ASK_PERSON = "ask_person"
    NOTIFY = "notify"
    ALERT = "alert"
    WAIT = "wait"


RETRIED = frozenset(
    {ActionKind.MOVE, ActionKind.START_AGENT, ActionKind.RUN, ActionKind.MERGE, ActionKind.CLEAN_UP}
)
"""Tried again within a limit. Every other kind happens once per key."""

PLACED = frozenset({ActionKind.START_AGENT, ActionKind.RUN})
"""Needs an offer: a machine, and an account when the job is an agent."""


@dataclass(frozen=True)
class Action:
    key: str
    """Unique. Whoever performs the action uses it as the token that proves the result is the one expected."""
    kind: ActionKind
    subject: str
    rule: str
    entry: int = 0
    """The stay in which it was decided. If the subject moved since, the action is stale."""
    version: int = 0
    to: str = ""
    """The stage the subject enters, for a move or for work that starts with one."""
    arguments: Mapping[str, JsonValue] = field(default_factory=dict)
    check_at: float = 0.0
    """When a wait must be looked at again; 0 when only `wake_on` may change the answer."""
    wake_on: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    reason: str = ""


class OutcomeStatus(StrEnum):
    STARTED = "started"
    """Work that goes on after the call; a later outcome with the same key ends it."""
    DONE = "done"
    FAILED = "failed"
    LOST = "lost"
    STALE = "stale"
    """The subject changed in between. Nothing happened, and the action may be ordered again."""
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Outcome:
    key: str
    status: OutcomeStatus
    at: float
    reason: str = ""
    not_before: float = 0.0
    """When the provider accepts work again. Such a failure is a closed door, not a try that was spent."""
    lease_until: float = 0.0
    session: str = ""
    touched: tuple[str, ...] = ()
    """Other subjects it created or changed, such as the members of a batch; they are looked at next."""

"""What the factory observed, and how a rule reads it. Collects nothing and decides nothing.

A fact has three answers: known, absent (somebody looked and it is not there) and unknown (nobody could look).
Only the first two may advance, reject or clean anything.
"""

import math
import operator
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, TypeAlias

JsonValue: TypeAlias = "None | bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue]"

OFFERS = "offers"
"""Shared fact `offers/<job>/<profile>`: the places where a job may run, best first."""
LIMIT = "limit"
"""Shared fact `limit/<resource>`: how much of a resource may be in use at once."""
_DECLARED = ".declared"


class FactStatus(StrEnum):
    KNOWN = "known"
    ABSENT = "absent"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Fact:
    value: JsonValue = None
    status: FactStatus = FactStatus.KNOWN
    observed_at: float = 0.0
    basis: str = ""
    """What it describes: a commit, `r<round>`, `e<entry>`, the key of a work, or the id of an episode."""
    evidence: str = ""
    reason: str = ""


class Binding(StrEnum):
    """What a fact describes. About anything else, it is absent."""

    COMMIT = "commit"
    ROUND = "round"
    ENTRY = "entry"
    WORK = "work"
    EPISODE = "episode"


class ValueType(StrEnum):
    """Values are as JSON gives them, so a replayed decision compares the same things."""

    TEXT = "text"
    NUMBER = "number"
    FLAG = "flag"
    LIST = "list"


@dataclass(frozen=True)
class FactDefinition:
    name: str
    type: ValueType
    collector: str
    values: tuple[str, ...] = ()
    bound: Binding | None = None
    valid_for: float = 0.0
    """Seconds until the observation is too old to use; 0 means it does not age."""


class Operator(StrEnum):
    EQUAL = "=="
    DIFFERENT = "!="
    LESS = "<"
    GREATER = ">"
    IN = "in"
    ABSENT = "absent"


@dataclass(frozen=True)
class Condition:
    fact: str
    operator: Operator
    literal: JsonValue = None


_COMPARISONS: Mapping[Operator, Callable[[Any, Any], bool]] = {
    Operator.EQUAL: operator.eq,
    Operator.DIFFERENT: operator.ne,
    Operator.LESS: operator.lt,
    Operator.GREATER: operator.gt,
    Operator.IN: lambda value, accepted: value in accepted,
}


def evaluate(condition: Condition, fact: Fact) -> bool | None:
    """Compare a settled fact with the literal; None when the fact is unknown.

    Every comparison with an absent fact is false, `!=` included: nothing was seen to be different.
    """
    if fact.status is FactStatus.UNKNOWN:
        return None
    if condition.operator is Operator.ABSENT:
        return fact.status is FactStatus.ABSENT
    if fact.status is FactStatus.ABSENT:
        return False
    return _COMPARISONS[condition.operator](fact.value, condition.literal)


def settle(definition: FactDefinition, fact: Fact | None, bases: frozenset[str] | None, now: float) -> Fact:
    """Return the fact as a rule may use it.

    Args:
        definition: What the flow declares about the fact.
        fact: What was collected, or None when nothing was.
        bases: What it may describe, or None when any basis serves.
        now: Seconds since the epoch.
    """
    if bases is not None and not bases:
        return Fact(status=FactStatus.ABSENT, reason=f"there is no {definition.bound} yet")
    if fact is None:
        return Fact(status=FactStatus.UNKNOWN, reason="not collected")
    if fact.status is not FactStatus.KNOWN:
        return fact
    # An observation far in the future comes from before the clock was set back, so its age is not known either.
    if definition.valid_for and abs(now - fact.observed_at) > definition.valid_for:
        return replace(fact, status=FactStatus.UNKNOWN, reason="the last observation is too old")
    if bases is not None and fact.basis not in bases:
        return replace(fact, status=FactStatus.ABSENT, reason=f"it is about another {definition.bound}")
    if not has_valid_value(definition, fact.value):
        return replace(fact, status=FactStatus.UNKNOWN, reason="the collected value is not valid")
    return fact


def has_valid_value(definition: FactDefinition, value: JsonValue) -> bool:
    match definition.type:
        case ValueType.FLAG:
            return isinstance(value, bool)
        case ValueType.NUMBER:
            # Every comparison with NaN is false, so a limit of NaN would never be reached.
            is_number = isinstance(value, int | float) and not isinstance(value, bool)
            return is_number and not (isinstance(value, float) and math.isnan(value))
        case ValueType.LIST:
            return isinstance(value, list)
        case ValueType.TEXT:
            return isinstance(value, str) and (not definition.values or value in definition.values)


def declared_job(name: str) -> str:
    """Return the job that a fact `<job>.declared` asks about; empty for any other fact."""
    return name.removesuffix(_DECLARED) if name.endswith(_DECLARED) else ""


def shared_key(name: str, *path: str) -> str:
    return "/".join((name, *path))

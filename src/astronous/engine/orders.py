"""What applying a rule may give, how an action is built, and when a job may be tried again. Pure."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from astronous.common.errors import StateError
from astronous.engine.actions import Action, ActionKind
from astronous.engine.facts import JsonValue
from astronous.engine.flow import Rule
from astronous.engine.situation import Situation
from astronous.engine.subjects import Work, WorkStatus


@dataclass(frozen=True)
class Blocked:
    """Nothing to order now. `check_at` 0 means that time alone will not change the answer."""

    reason: str
    check_at: float = 0.0
    wake_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class Exhausted:
    """The tries or the time ran out."""

    reason: str
    alert_only: bool = False
    """The move itself fails, so another move would not help; only a person can."""


Step = tuple[Action, ...] | Blocked | Exhausted


@dataclass(frozen=True)
class Order:
    """What tells one action of a rule from another."""

    kind: ActionKind
    key: str
    reason: str
    to: str = ""
    arguments: Mapping[str, JsonValue] | None = None


def build_action(situation: Situation, rule: Rule, order: Order) -> Action:
    subject = situation.subject
    return Action(
        key=order.key,
        kind=order.kind,
        subject=subject.key,
        rule=rule.id,
        entry=subject.entry,
        version=subject.version,
        to=order.to,
        arguments=order.arguments or {},
        facts=tuple(f"{subject.key}/{condition.fact}" for condition in rule.when),
        reason=order.reason,
    )


_KEY = re.compile(r"(?P<slot>.+?)/e(?P<entry>\d+)/(?P<basis>.*)/a(?P<number>\d+)")


@dataclass(frozen=True)
class Job:
    """One job about one thing in one stay: the unit that the limit of attempts counts."""

    slot: str
    entry: int
    basis: str

    @classmethod
    def parse(cls, subject: str, key: str) -> "tuple[Job, int]":
        """Read the job and the number of the try back from the key of an action."""
        match = _KEY.fullmatch(key.removeprefix(f"{subject}/"))
        if not match:
            raise StateError(f"{key!r} is not the key of an action about {subject}")
        return cls(match["slot"], int(match["entry"]), match["basis"]), int(match["number"])

    def key(self, situation: Situation, number: int) -> str:
        return f"{situation.subject.key}/{self.slot}/e{self.entry}/{self.basis}/a{number}"

    def ended_tries(self, situation: Situation) -> list[Work]:
        """Return the tries that ended, newest first."""
        found = [
            work
            for work in situation.subject.work
            if Job(work.slot, work.entry, work.basis) == self and work.status is not WorkStatus.OPEN
        ]
        return sorted(found, key=lambda work: -work.number)


def next_try(situation: Situation, job: Job) -> int | Blocked | Exhausted:
    """Return the number of the next try, or why there is none now.

    A try that finished without leaving its result counts too, or a job that reports nothing would run forever.
    """
    tries = job.ended_tries(situation)
    if not tries:
        return 1
    limits = situation.flow.limits
    is_move = job.slot.startswith(f"{ActionKind.MOVE}:")
    allowed = limits.attempts if is_move else situation.stage.attempts or limits.attempts
    cause = tries[0].reason or f"{tries[0].status} without a result"
    # A closed provider already says when to come back, and `places` avoids its offer until then.
    spent = sum(not _was_turned_away(work) for work in tries)
    if spent >= allowed:
        return Exhausted(f"{job.slot} was tried {spent} time(s): {cause}", is_move)
    if _was_turned_away(tries[0]):
        # Work without an offer, such as a merge, has nowhere else to go until then.
        if not tries[0].offer and tries[0].not_before > situation.now:
            return Blocked(f"{job.slot} accepts no work yet: {cause}", tries[0].not_before)
        return tries[0].number + 1
    # Doubling without an end would not fit in a number; far before that, `retry_max` rules.
    delay = min(limits.retry_first * 2 ** min(spent - 1, 64), limits.retry_max)
    # An end further ahead than the delay means that the clock was set back; waiting for it could take days.
    if abs(situation.now - tries[0].ended_at) < delay:
        return Blocked(f"{job.slot} waits before the next try: {cause}", tries[0].ended_at + delay)
    return tries[0].number + 1


def _was_turned_away(work: Work) -> bool:
    """Tell whether a provider refused the work until later; a time already past is an ordinary failure."""
    return work.not_before > work.ended_at

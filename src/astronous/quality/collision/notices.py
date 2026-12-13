"""Decides who must hear about a collision. Delivery belongs to the caller.

Each pair of branches and file is one topic: it is announced once, again when the colliding lines change, and
closed when the collision is gone.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from astronous.quality.collision.model import BASE, Collision, Report

_LISTED_COLLISIONS = 4
_EVIDENCE_LENGTH = 200


@dataclass(frozen=True)
class Notice:
    """One message. Store the delivered ones and pass them to the next `plan_notices`."""

    topic: str
    recipients: tuple[str, ...]
    sides: tuple[str, str]
    urgent: bool
    text: str
    keys: frozenset[str]


@dataclass(frozen=True)
class NoticePlan:
    """What to deliver. A notice in `send` replaces the earlier one on the same topic."""

    send: tuple[Notice, ...]
    close: tuple[Notice, ...]


def plan_notices(report: Report, delivered: Iterable[Notice], severity: str) -> NoticePlan:
    """Compare a report with the notices already delivered.

    A topic whose branches could not be checked stays open: not checked does not mean solved.
    """
    current = {notice.topic: notice for notice in _notices(report.at_least(severity))}
    earlier = {notice.topic: notice for notice in delivered}
    in_doubt = [set(item.sides) for item in report.unchecked]
    send = [
        notice
        for topic, notice in current.items()
        if topic not in earlier or not notice.keys <= set(earlier[topic].keys)
    ]
    close = [
        notice
        for topic, notice in earlier.items()
        if topic not in current and not any(sides <= set(notice.sides) for sides in in_doubt)
    ]
    return NoticePlan(tuple(send), tuple(close))


def _notices(collisions: Iterable[Collision]) -> list[Notice]:
    topics: dict[str, list[Collision]] = {}
    for collision in collisions:
        topics.setdefault(f"collision:{'..'.join(collision.sides)}:{collision.path}", []).append(collision)
    return [
        Notice(
            topic=topic,
            recipients=tuple(side for side in group[0].sides if side != BASE),
            sides=group[0].sides,
            urgent=any(collision.severity == "high" for collision in group),
            text=_text(group),
            keys=frozenset(collision.key for collision in group),
        )
        for topic, group in sorted(topics.items())
    ]


def _text(collisions: list[Collision]) -> str:
    lines = []
    for collision in collisions[:_LISTED_COLLISIONS]:
        lines.append(collision.summary)
        lines += [f"  {side}: {_cut(text)}" for side, text in collision.evidence.items()]
    if hidden := len(collisions) - _LISTED_COLLISIONS:
        lines += [f"and {hidden} more in the same file"] if hidden > 0 else []
    return "\n".join([*lines, collisions[0].advice])


def _cut(text: str) -> str:
    """Cut by bytes, the unit in which `messaging` limits a text."""
    return text.encode()[:_EVIDENCE_LENGTH].decode(errors="ignore")

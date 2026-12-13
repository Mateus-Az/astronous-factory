"""Chooses where a job runs, among the offers with room. The order of preference comes with the offers."""

from collections.abc import Mapping, Sequence
from typing import Any, TypeGuard

from astronous.engine.facts import LIMIT, OFFERS, FactStatus, JsonValue, shared_key
from astronous.engine.flow import Rule
from astronous.engine.orders import Blocked
from astronous.engine.situation import AREA, UNDECLARED, Situation
from astronous.engine.subjects import Work


def find_place(situation: Situation, rule: Rule, tries: Sequence[Work]) -> Blocked | dict[str, JsonValue]:
    """Reserve the first offer with room, the ones not tried yet first, and return it with what it uses."""
    pool = shared_key(OFFERS, rule.job, situation.subject.profile)
    fact = situation.offers(rule.job)
    if fact.status is not FactStatus.KNOWN or not isinstance(fact.value, list) or not fact.value:
        return Blocked(f"no place for {rule.job}: {fact.reason or 'nothing is offered'}", 0.0, (pool,))
    offers = [offer for offer in fact.value if _is_complete(offer)]
    if not offers:
        return Blocked(f"no place for {rule.job}: no offer has an id and whole amounts in uses", 0.0, (pool,))
    tried = [work.offer for work in tries]
    closed = {work.offer: work.not_before for work in tries if work.not_before > situation.now}
    areas = _areas(situation) if rule.exclusive_areas else {}
    obstacles: dict[str, str] = {}
    for offer in sorted(offers, key=lambda offer: tried.count(str(offer["id"]))):
        if offer["id"] in closed:
            continue
        uses = {**offer["uses"], **areas}
        resource, reason = situation.capacity.obstacle(uses)
        if not resource:
            situation.capacity.reserve(uses)
            return {"offer": dict(offer), "uses": uses}
        obstacles[resource] = reason
    return _blocked(rule, pool, obstacles, closed)


def _is_complete(offer: JsonValue) -> TypeGuard[Mapping[str, Any]]:
    """Tell whether an offer says what it uses; taking one that does not would pass every limit."""
    if not isinstance(offer, Mapping) or not isinstance(offer.get("id"), str) or not offer["id"]:
        return False
    uses = offer.get("uses")
    # `obstacle` answers with an empty name when nothing is in the way, so no resource may have one.
    if not isinstance(uses, Mapping) or "" in uses:
        return False
    return all(type(count) is int and count >= 0 for count in uses.values())


def _blocked(rule: Rule, pool: str, obstacles: Mapping[str, str], closed: Mapping[str, float]) -> Blocked:
    reasons = [obstacles[resource] for resource in sorted(obstacles)]
    reasons += [f"{offer} accepts no work yet" for offer in sorted(closed)]
    wake_on = {pool} | {shared_key(LIMIT, resource) for resource in obstacles}
    reason = f"no place for {rule.job}: {'; '.join(reasons)}"
    return Blocked(reason, min(closed.values(), default=0.0), tuple(sorted(wake_on)))


def _areas(situation: Situation) -> dict[str, int]:
    subject = situation.subject
    return {f"{AREA}{subject.repository}/{name}": 1 for name in subject.areas or (UNDECLARED,)}

"""Decides who is told what, now. Pure: the same matters and ledger give the same plan in any order."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from astronous.observability.notices.model import Delivery, Entry, Item, Ledger, Matter, Person, Plan, Rules
from astronous.observability.notices.quiet import is_quiet


@dataclass(frozen=True)
class _Candidate:
    matter: Matter
    entry: Entry
    target: str
    ready: float
    escalation: bool


def plan(
    matters: Iterable[Matter], ledger: Ledger, people: Mapping[str, Person], rules: Rules, now: float
) -> Plan:
    """Return the deliveries to attempt and the ledger with what was seen. Delivery results come later."""
    ordered = sorted(matters, key=lambda matter: (matter.reason, matter.person, matter.since))
    unique = list({matter.reason: matter for matter in reversed(ordered)}.values())
    routed, unrouted = _route(unique, people, rules)
    refreshed = _refresh(ledger, routed, now, rules)
    candidates = [
        candidate for matter in routed if (candidate := _candidate(matter, refreshed, people, rules, now))
    ]
    deliveries, held = _group(candidates, people, rules, now)
    return Plan(deliveries, refreshed, held, unrouted)


def _route(
    matters: list[Matter], people: Mapping[str, Person], rules: Rules
) -> tuple[list[Matter], tuple[str, ...]]:
    routed: list[Matter] = []
    unrouted: list[str] = []
    for matter in matters:
        owner = matter.person if matter.person in people else rules.default_person
        if owner in people:
            routed.append(replace(matter, person=owner))
        else:
            unrouted.append(matter.reason)
    return routed, tuple(sorted(unrouted))


def _refresh(ledger: Ledger, matters: list[Matter], now: float, rules: Rules) -> Ledger:
    present = {matter.reason: matter for matter in matters}
    entries: dict[str, Entry] = {}
    for reason, entry in ledger.entries.items():
        if reason in present and present[reason].person == entry.owner:
            entries[reason] = replace(entry, last_seen=now, gone_since=0.0)
        elif reason not in present and not _forgotten(entry, now, rules):
            entries[reason] = replace(entry, gone_since=entry.gone_since or now)
    for reason, matter in present.items():
        entries.setdefault(reason, Entry(reason, matter.person, matter.person, 0, now, now, 0.0, 0, 0.0, 0.0))
    return Ledger(entries)


def _forgotten(entry: Entry, now: float, rules: Rules) -> bool:
    return entry.gone_since > 0 and now - entry.gone_since >= rules.forget_after_s


def _candidate(
    matter: Matter, ledger: Ledger, people: Mapping[str, Person], rules: Rules, now: float
) -> _Candidate | None:
    entry = ledger.entries[matter.reason]
    if now < entry.next_try:
        return None
    if entry.sent_at == 0:
        return _Candidate(matter, entry, entry.person, entry.first_seen, False)
    current = people.get(entry.person)
    if (
        current is None
        or not current.escalate_to
        or current.escalate_to not in people
        or entry.level >= rules.max_level
    ):
        return None
    ready = entry.sent_at + current.escalate_after_s
    if now < ready:
        return None
    return _Candidate(matter, entry, current.escalate_to, ready, True)


def _group(
    candidates: list[_Candidate], people: Mapping[str, Person], rules: Rules, now: float
) -> tuple[tuple[Delivery, ...], tuple[str, ...]]:
    by_person: dict[str, list[_Candidate]] = {}
    for candidate in candidates:
        by_person.setdefault(candidate.target, []).append(candidate)
    deliveries: list[Delivery] = []
    held: list[str] = []
    for name in sorted(by_person):
        group = sorted(by_person[name], key=lambda c: (not c.matter.urgent, c.matter.since, c.matter.reason))
        eligible = [c for c in group if c.matter.urgent] if is_quiet(people[name].quiet, now) else group
        if not eligible or not _ready(eligible, rules, now) or len(deliveries) >= rules.max_deliveries:
            held.extend(c.matter.reason for c in group)
            continue
        chosen = {c.matter.reason for c in eligible}
        held.extend(c.matter.reason for c in group if c.matter.reason not in chosen)
        deliveries.append(_delivery(name, eligible, rules))
    return tuple(deliveries), tuple(sorted(held))


def _ready(eligible: list[_Candidate], rules: Rules, now: float) -> bool:
    if any(c.matter.urgent for c in eligible) or len(eligible) >= rules.max_items:
        return True
    return now - min(c.ready for c in eligible) >= rules.group_window_s


def _delivery(name: str, eligible: list[_Candidate], rules: Rules) -> Delivery:
    shown = eligible[: rules.max_items]
    items = tuple(
        Item(
            c.matter.reason,
            c.matter.project,
            c.matter.summary,
            c.matter.since,
            c.entry.owner if c.escalation else "",
        )
        for c in shown
    )
    return Delivery(name, items, len(eligible) - len(shown), any(c.matter.urgent for c in shown))

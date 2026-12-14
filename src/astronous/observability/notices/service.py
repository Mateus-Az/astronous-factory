"""One run: plan, deliver, remember. The ledger is saved after each delivery, so a crash repeats at most one message."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace

from astronous.common.errors import AdapterError, StateError
from astronous.observability.notices import store
from astronous.observability.notices.compose import render
from astronous.observability.notices.decide import plan
from astronous.observability.notices.model import Delivery, Entry, Ledger, Matter, Rules
from astronous.observability.notices.settings import Settings
from astronous.observability.notices.store import Layout


@dataclass(frozen=True)
class Report:
    sent: tuple[str, ...] = ()
    waiting: tuple[str, ...] = ()
    unrouted: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


def notify(
    settings: Settings, layout: Layout, matters: Iterable[Matter], now: float, dry_run: bool = False
) -> Report:
    """Tell people what waits for them, once per reason, and escalate what nobody answers.

    Raises:
        StateError: There are more matters than `max_reasons`, or the ledger is corrupt.
    """
    listed = list(matters)
    if len(listed) > settings.max_reasons:
        raise StateError(
            f"{len(listed)} matters is above the limit of {settings.max_reasons}; list only what waits"
        )
    with store.locked(layout):
        decided = plan(listed, store.load(layout), settings.people, settings.rules, now)
        if dry_run:
            sent = tuple(item.reason for delivery in decided.deliveries for item in delivery.items)
            return Report(sent, decided.held, decided.unrouted)
        ledger, sent_reasons, failures = _deliver_all(
            settings, layout, decided.ledger, decided.deliveries, now
        )
    return Report(tuple(sent_reasons), decided.held, decided.unrouted, tuple(failures))


def _deliver_all(
    settings: Settings, layout: Layout, ledger: Ledger, deliveries: Sequence[Delivery], now: float
) -> tuple[Ledger, list[str], list[str]]:
    store.save(layout, ledger)
    sent: list[str] = []
    failures: list[str] = []
    for delivery in deliveries:
        reasons = [item.reason for item in delivery.items]
        error = try_channels(settings, delivery, now)
        ledger = _record(ledger, delivery, error is None, now, settings.rules)
        store.save(layout, ledger)
        if error is None:
            sent.extend(reasons)
        else:
            failures.append(f"{delivery.person}: {error}")
    return ledger, sent, failures


def try_channels(settings: Settings, delivery: Delivery, now: float) -> str | None:
    message = render(delivery, now, settings.rules.max_chars)
    problems: list[str] = []
    for name in settings.people[delivery.person].channels:
        channel = settings.channels[name]
        try:
            channel.send(message)
        except AdapterError as error:
            problems.append(str(error))
            continue
        return None
    return "; ".join(problems)


def _record(ledger: Ledger, delivery: Delivery, delivered: bool, now: float, rules: Rules) -> Ledger:
    entries = dict(ledger.entries)
    for item in delivery.items:
        entry = entries[item.reason]
        entries[item.reason] = (
            _delivered(entry, delivery.person, now) if delivered else _failed(entry, now, rules)
        )
    return Ledger(entries)


def _delivered(entry: Entry, person: str, now: float) -> Entry:
    level = entry.level + (1 if entry.sent_at > 0 else 0)
    return replace(entry, person=person, level=level, sent_at=now, attempts=0, next_try=0.0)


def _failed(entry: Entry, now: float, rules: Rules) -> Entry:
    wait = min(rules.retry_s * 2**entry.attempts, rules.retry_max_s)
    return replace(entry, attempts=entry.attempts + 1, next_try=now + wait)

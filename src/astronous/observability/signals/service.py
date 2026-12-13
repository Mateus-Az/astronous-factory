"""One cycle: read the sources that are due, decide, send the operations, then remember. I/O around a pure decision."""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from astronous.common.errors import AstronousError
from astronous.observability.signals import budget as budgets
from astronous.observability.signals import store
from astronous.observability.signals.cases import close_request, decide
from astronous.observability.signals.facts import Batch, parse_batch
from astronous.observability.signals.model import Fact, Ledger, Operation
from astronous.observability.signals.settings import Settings
from astronous.observability.signals.sink import OutboxSink, RequestSink
from astronous.observability.signals.sources import Source
from astronous.observability.signals.store import Layout


@dataclass(frozen=True)
class Report:
    opened: tuple[str, ...] = ()
    added: tuple[str, ...] = ()
    closed: tuple[str, ...] = ()
    held: tuple[str, ...] = ()
    skipped: int = 0
    errors: tuple[str, ...] = field(default_factory=tuple)


def poll(settings: Settings, layout: Layout, now: float, sink: RequestSink | None = None) -> Report:
    """Read every source that is due and apply what they say. A failing source is reported; the others still count."""
    due = [source for source in settings.sources if _is_due(source, store.load(layout), now)]
    batches, errors, read = _read_all(due, settings, now)
    return ingest(settings, layout, batches, now, sink, read, errors)


def ingest(
    settings: Settings,
    layout: Layout,
    batches: Iterable[Batch],
    now: float,
    sink: RequestSink | None = None,
    sources_read: Sequence[str] = (),
    errors: Sequence[str] = (),
) -> Report:
    """Apply facts already read. Two processes calling this at once are serialized by the ledger lock."""
    chosen = sink or OutboxSink(layout.outbox, settings.outbox_max_files)
    batch_list = list(batches)
    facts = [fact for batch in batch_list for fact in batch.facts]
    with store.locked(layout):
        ledger = store.load(layout)
        derived, ledger, unbudgeted = _apply_budgets(settings, ledger, batch_list, now)
        plan = decide(ledger, [*facts, *derived], now, settings.limits)
        _send(chosen, plan.operations)
        marked = {**plan.ledger.last_read, **dict.fromkeys(sources_read, now)}
        store.save(layout, replace(plan.ledger, last_read=marked))
    skipped = sum(batch.skipped for batch in batch_list) + unbudgeted
    return _report(plan.operations, plan.held, skipped, errors)


def close(
    settings: Settings, layout: Layout, wanted: str, now: float, sink: RequestSink | None = None
) -> Report:
    """Mark the case of request `wanted` closed, so the cause returning later is a regression."""
    chosen = sink or OutboxSink(layout.outbox, settings.outbox_max_files)
    with store.locked(layout):
        ledger, operations = close_request(store.load(layout), wanted, now)
        _send(chosen, operations)
        store.save(layout, ledger)
    return _report(operations, (), 0, ())


def _send(sink: RequestSink, operations: Sequence[Operation]) -> None:
    if isinstance(sink, OutboxSink):
        sink.check_room(len(operations))
    for operation in operations:
        sink.send(operation)


def _is_due(source: Source, ledger: Ledger, now: float) -> bool:
    return now - ledger.last_read.get(source.name, -math.inf) >= source.every_s


def _read_all(
    sources: Iterable[Source], settings: Settings, now: float
) -> tuple[list[Batch], list[str], list[str]]:
    batches: list[Batch] = []
    errors: list[str] = []
    read: list[str] = []
    for source in sources:
        try:
            batches.append(parse_batch(source.read(), now, settings.max_facts))
            read.append(source.name)
        except AstronousError as error:
            errors.append(f"{source.name}: {error}")
    return batches, errors, read


def _apply_budgets(
    settings: Settings, ledger: Ledger, batches: Iterable[Batch], now: float
) -> tuple[list[Fact], Ledger, int]:
    entries = sorted(
        (entry for batch in batches for entry in batch.measurements),
        key=lambda entry: (str(entry.get("project")), str(entry.get("metric"))),
    )
    facts: list[Fact] = []
    baselines = dict(ledger.baselines)
    unbudgeted = 0
    for entry in entries:
        samples = _samples(entry)
        found = settings.budgets.get((str(entry.get("project")), str(entry.get("metric"))))
        if found is None or samples is None:
            unbudgeted += 1
            continue
        name = f"{entry['project']}/{found.metric}"
        verdict = budgets.evaluate(found, samples, baselines.get(name, ()))
        baselines[name] = budgets.next_baseline(baselines.get(name, ()), verdict)
        fact = budgets.verdict_fact(found, verdict, str(entry["project"]), now)
        if fact is not None:
            facts.append(fact)
    return facts, replace(ledger, baselines=baselines), unbudgeted


def _samples(entry: Mapping[str, Any]) -> list[float] | None:
    raw = entry.get("samples")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 1000:
        return None
    if not all(
        isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
        for value in raw
    ):
        return None
    return [float(value) for value in raw]


def _report(
    operations: Sequence[Operation], held: Sequence[str], skipped: int, errors: Sequence[str]
) -> Report:
    def causes(action: str) -> tuple[str, ...]:
        return tuple(sorted(operation.request_id for operation in operations if operation.action == action))

    return Report(causes("open"), causes("add"), causes("close"), tuple(held), skipped, tuple(errors))

"""Decides what each cause needs. Pure: the same facts and ledger give the same plan in any order."""

from collections.abc import Iterable
from dataclasses import replace

from astronous.observability.signals.model import (
    CLOSED,
    OPEN,
    Case,
    Fact,
    Ledger,
    Limits,
    Operation,
    Plan,
    request_id,
    severity_rank,
)


def merge_facts(facts: Iterable[Fact]) -> dict[str, Fact]:
    """Fold the facts of each cause into one: counts add up, the latest wording wins, a problem beats a tie."""
    ordered = sorted(
        facts,
        key=lambda fact: (fact.time, not fact.resolved, fact.title, fact.detail, fact.severity, fact.count),
    )
    merged: dict[str, Fact] = {}
    for fact in ordered:
        earlier = merged.get(fact.cause)
        if earlier is None:
            merged[fact.cause] = fact
            continue
        severity = max(fact.severity, earlier.severity, key=severity_rank)
        merged[fact.cause] = replace(fact, severity=severity, count=earlier.count + fact.count)
    return merged


def decide(ledger: Ledger, facts: Iterable[Fact], now: float, limits: Limits) -> Plan:
    """Return the operations to send and the ledger that holds once they are sent."""
    cases = dict(ledger.cases)
    opened = [moment for moment in ledger.opened if moment > now - limits.window_s]
    operations: list[Operation] = []
    held: list[str] = []
    merged = merge_facts(facts)
    for cause in sorted(merged, key=lambda name: (-severity_rank(merged[name].severity), name)):
        fact, case = merged[cause], cases.get(cause)
        if case is not None and case.status == OPEN:
            updated, operation = _seen_while_open(case, fact, now, limits)
        elif fact.resolved:
            continue
        elif _flooded(cases, opened, now, limits):
            held.append(cause)
            continue
        else:
            updated, operation = _open(case, fact, now)
            opened.append(now)
        cases[cause] = updated
        if operation is not None:
            operations.append(operation)
    kept = _prune(cases, limits.max_cases)
    return Plan(tuple(operations), replace(ledger, cases=kept, opened=tuple(opened)), tuple(held))


def close_request(ledger: Ledger, wanted: str, now: float) -> tuple[Ledger, tuple[Operation, ...]]:
    """Mark the case of a request closed, for example because the request reached `main`."""
    for cause, case in sorted(ledger.cases.items()):
        if case.request_id == wanted and case.status == OPEN:
            updated, operation = _close(case, now)
            return replace(ledger, cases={**ledger.cases, cause: updated}), (operation,)
    return ledger, ()


def _flooded(cases: dict[str, Case], opened: list[float], now: float, limits: Limits) -> bool:
    open_now = sum(1 for case in cases.values() if case.status == OPEN)
    return len(opened) >= limits.max_opens_per_window or open_now >= limits.max_open


def _open(previous: Case | None, fact: Fact, now: float) -> tuple[Case, Operation]:
    generation = 1 if previous is None else previous.generation + 1
    identifier = request_id(fact.cause, generation)
    case = Case(
        cause=fact.cause,
        request_id=identifier,
        generation=generation,
        status=OPEN,
        first_seen=fact.time,
        last_seen=fact.time,
        occurrences=fact.count,
        unnoted=0,
        severity=fact.severity,
        last_note=now,
        closed_at=0.0,
        regressions=(previous.regressions + 1) if previous else 0,
    )
    return case, _open_operation(case, fact, previous)


def _open_operation(case: Case, fact: Fact, previous: Case | None) -> Operation:
    lines = [fact.detail] if fact.detail else []
    if previous is not None:
        lines.append(
            f"Regression: this cause was closed with request {previous.request_id} and has returned."
        )
    lines.append(f"Cause: {fact.cause}. Seen {case.occurrences} time(s) so far.")
    return Operation(
        id=case.request_id,
        action="open",
        request_id=case.request_id,
        cause=case.cause,
        project=fact.project,
        title=(f"Regression: {fact.title}" if previous else fact.title),
        text="\n".join(lines),
        done_when=f"{fact.cause} no longer appears in its source",
        priority=severity_rank(fact.severity),
        regression=previous is not None,
        previous_request_id=previous.request_id if previous else "",
    )


def _seen_while_open(case: Case, fact: Fact, now: float, limits: Limits) -> tuple[Case, Operation | None]:
    if fact.resolved:
        return _close(case, now)
    severity = max(case.severity, fact.severity, key=severity_rank)
    seen = replace(
        case,
        occurrences=case.occurrences + fact.count,
        unnoted=case.unnoted + fact.count,
        last_seen=max(case.last_seen, fact.time),
        severity=severity,
    )
    if now - case.last_note < limits.add_interval_s:
        return seen, None
    note = Operation(
        id=f"{case.request_id}-n{seen.occurrences}",
        action="add",
        request_id=case.request_id,
        cause=case.cause,
        project=fact.project,
        title=fact.title,
        text=f"Seen {seen.unnoted} more time(s); {seen.occurrences} in total. Latest: {fact.title}",
        done_when="",
        priority=severity_rank(severity),
        regression=False,
        previous_request_id="",
    )
    return replace(seen, unnoted=0, last_note=now), note


def _close(case: Case, now: float) -> tuple[Case, Operation]:
    closed = replace(case, status=CLOSED, closed_at=now, unnoted=0)
    project = case.cause.split("/", 1)[0]
    operation = Operation(
        id=f"{case.request_id}-close",
        action="close",
        request_id=case.request_id,
        cause=case.cause,
        project=project,
        title="",
        text=f"The cause {case.cause} stopped appearing after {case.occurrences} occurrence(s).",
        done_when="",
        priority=0,
        regression=False,
        previous_request_id="",
    )
    return closed, operation


def _prune(cases: dict[str, Case], max_cases: int) -> dict[str, Case]:
    excess = len(cases) - max_cases
    if excess <= 0:
        return cases
    closed = sorted(
        (case for case in cases.values() if case.status == CLOSED),
        key=lambda case: (case.closed_at, case.cause),
    )
    dropped = {case.cause for case in closed[:excess]}
    return {cause: case for cause, case in cases.items() if cause not in dropped}

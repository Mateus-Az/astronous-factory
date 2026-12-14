"""One cycle: read the host, tell the factory, send what is missing. The only place that writes to a host."""

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from typing import Protocol

from astronous.common.clock import Clock
from astronous.delivery.host.inbound import interpret
from astronous.delivery.host.model import (
    Changes,
    Check,
    CodeHost,
    Delivery,
    Draft,
    Factory,
    HostError,
    HostUnavailableError,
    Link,
    Note,
    Proposal,
)
from astronous.delivery.host.outbound import ORDER, Step, StepKind, Work, missing_step
from astronous.delivery.host.state import State

FIRST_RETRY = 60.0
LONGEST_RETRY = 3600.0
KEPT_PUSHES = 5


class Store(Protocol):
    def load(self) -> State: ...

    def save(self, state: State) -> None: ...


@dataclass
class Report:
    """What one cycle did."""

    events: int = 0
    steps: list[Step] = field(default_factory=list)
    """Sent, or only planned when `sent` is false."""
    sent: bool = False
    problems: list[str] = field(default_factory=list)
    more: bool = False
    """There is work left that can be done right away."""
    retry_at: float = 0.0
    """Nothing is asked of the host before this time."""


@dataclass(frozen=True)
class Connector:
    host: CodeHost
    factory: Factory
    store: Store
    work: Work
    clock: Clock
    lock: Callable[[], AbstractContextManager[None]]
    """Held for a whole cycle, so two processes of one project never send at the same time."""

    def plan(self) -> Report:
        """Return every write that is missing, without calling the host or changing anything."""
        links = self.store.load().links
        report = Report()
        for delivery in _ordered(self.factory.deliveries()):
            link = links.get(delivery.request, Link(delivery.request))
            report.steps += [
                step for kind in ORDER if (step := missing_step(kind, delivery, link, self.work))
            ]
        return report

    def cycle(self) -> Report:
        """Read, tell and send once. A host that cannot be reached ends the cycle and sets when to try again."""
        with self.lock():
            state = self.store.load()
            if self.clock() < state.retry_at:
                return Report(
                    retry_at=state.retry_at, problems=["waiting until the host accepts calls again"]
                )
            before = replace(state, links=dict(state.links))
            report = Report(sent=self.work.settings.send)
            try:
                self._receive(state, report)
                self._deliver(state, report)
                state.failures, state.retry_at = 0, 0.0
            except HostError as error:
                asked = error.retry_at if isinstance(error, HostUnavailableError) else 0.0
                state.failures += 1
                state.retry_at = max(asked, self.clock() + _pause(state.failures))
                report.problems.append(str(error))
                report.retry_at = state.retry_at
            finally:
                if state != before:
                    self.store.save(state)
            return report

    def _receive(self, state: State, report: Report) -> None:
        changes = self.host.changes(state.cursor, list(state.links.values()))
        self._tell(changes, state, report)
        state.cursor = dict(changes.cursor)
        report.more = not changes.complete

    def _tell(self, changes: Changes, state: State, report: Report) -> None:
        """Give the events to the factory first and keep the links after: a crash between repeats, never loses."""
        reading = interpret(changes, state.links, self.work.settings)
        report.events += sum([self.factory.accept(event) for event in reading.events])
        state.links = reading.links

    def _deliver(self, state: State, report: Report) -> None:
        for delivery in _ordered(self.factory.deliveries()):
            link = state.links.get(delivery.request, Link(delivery.request))
            if link.retry_at > self.clock():
                continue
            for kind in ORDER:
                step = missing_step(kind, delivery, state.links.get(delivery.request, link), self.work)
                if step is None:
                    continue
                if not self.work.settings.send:
                    report.steps.append(step)
                    continue
                if len(report.steps) >= self.work.settings.writes_per_cycle:
                    report.more = True
                    return
                if not self._try(step, delivery, state, report):
                    break

    def _try(self, step: Step, delivery: Delivery, state: State, report: Report) -> bool:
        try:
            self._perform(step, delivery, state, report)
        except HostUnavailableError:
            raise
        except HostError as error:
            link = state.links[delivery.request]
            failures = link.failures + 1
            retry_at = self.clock() + _pause(failures)
            state.links[delivery.request] = replace(link, failures=failures, retry_at=retry_at)
            report.problems.append(f"{delivery.request}: {step.kind}: {error}")
            return False
        link = state.links[delivery.request]
        sent = {**link.sent, step.kind: step.digest}
        state.links[delivery.request] = replace(link, sent=sent, failures=0, retry_at=0.0)
        report.steps.append(step)
        return True

    def _perform(self, step: Step, delivery: Delivery, state: State, report: Report) -> None:
        request = delivery.request
        link = state.links.setdefault(request, Link(request))
        if step.kind is StepKind.PUSH:
            known = tuple(commit for commit in link.pushes if commit != delivery.commit)
            pushes = (*known, delivery.commit)[-KEPT_PUSHES:]
            state.links[request] = replace(link, branch=step.target, pushes=pushes)
            # Saved before the push: after a crash the commit on the branch is still known to be ours.
            self.store.save(state)
            self.host.push(step.target, delivery.commit, pushes)
        elif step.kind is StepKind.PROPOSE:
            draft = Draft(request, link.branch, delivery.commit, step.title, step.body)
            shown = self.host.propose(draft, link.proposal)
            state.links[request] = replace(link, proposal=shown.number)
            self._tell(_only(shown), state, report)
        elif step.kind is StepKind.CHECK:
            self.host.report(Check(request, delivery.commit, delivery.result, step.body))
        else:
            number = link.issue or link.proposal
            comment = self.host.comment(Note(request, number, step.body), link.comment)
            state.links[request] = replace(link, comment=comment)


def _only(proposal: Proposal) -> Changes:
    return Changes(cursor={}, proposals=(proposal,))


def _ordered(deliveries: Iterable[Delivery]) -> list[Delivery]:
    return sorted(deliveries, key=lambda delivery: delivery.request)


def _pause(failures: int) -> float:
    return float(min(FIRST_RETRY * 2 ** min(failures - 1, 10), LONGEST_RETRY))

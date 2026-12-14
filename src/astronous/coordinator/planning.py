"""Decides about the subjects of one cycle, one after the other in fair order. Pure: values in, decisions out.

One by one, because each start changes which account is the least used: ten new tasks spread over three accounts
instead of filling the first one. It also makes every decision small enough to be repeated alone.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from astronous.coordinator.fairness import Candidate, Share, order
from astronous.engine.actions import Action, ActionKind
from astronous.engine.decide import decide
from astronous.engine.facts import LIMIT, OFFERS, Fact
from astronous.engine.flow import Flow
from astronous.engine.situation import AREA, UNDECLARED
from astronous.engine.subjects import State, Subject

OfferFor = Callable[[str, str, Mapping[str, int]], Fact]
"""Subject key, flow job and what is in use now, to the offers for that job."""


@dataclass(frozen=True)
class Due:
    """A subject to decide about, and what decides its turn."""

    subject: Subject
    flow: Flow
    candidate: Candidate


@dataclass(frozen=True)
class Decision:
    """One subject, what was known about it, and what was decided. `decide` gives the same again from it."""

    subject: Subject
    flow_hash: str
    reserved: Mapping[str, int]
    facts: Mapping[str, Fact]
    actions: tuple[Action, ...]


@dataclass
class _KnownFacts(Mapping[str, Fact]):
    """Facts of one subject. Offers are built when a rule asks for them, since most subjects need none."""

    subject: str
    shared: Mapping[str, Fact]
    offer_for: OfferFor
    used: Mapping[str, int]
    read: dict[str, Fact] = field(default_factory=dict)

    def __getitem__(self, key: str) -> Fact:
        if key not in self.read:
            is_offer = key.startswith(f"{OFFERS}/")
            found = (
                self.offer_for(self.subject, key.split("/")[1], self.used) if is_offer else self.shared[key]
            )
            self.read[key] = found
        return self.read[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.read)

    def __len__(self) -> int:
        return len(self.read)


def decide_in_order(
    dues: Sequence[Due],
    facts: Mapping[str, Fact],
    offer_for: OfferFor,
    reserved: Mapping[str, int],
    now: float,
) -> list[Decision]:
    """Decide about every subject, reserving what each start takes before the next one is looked at."""
    used = dict(reserved)
    decisions = []
    for due in dues:
        known = _KnownFacts(due.subject.key, facts, offer_for, used)
        actions = tuple(decide(due.flow, State((due.subject,), used), known, now))
        decisions.append(
            Decision(
                due.subject,
                due.flow.hash,
                _relevant(used, due.subject, known.read),
                dict(known.read),
                actions,
            )
        )
        for action in actions:
            for resource, count in _uses(action).items():
                used[resource] = used.get(resource, 0) + count
    return decisions


def describe_candidate(flow: Flow, subject: Subject, priority: int = 0) -> Candidate:
    """Say what decides the turn of a request or a batch: what started goes on before something new starts."""
    declared = flow.subjects[subject.kind]
    waits_to_start = subject.is_new and subject.stage == declared.initial
    return Candidate(
        subject.key,
        subject.repository,
        subject.since,
        priority,
        has_started=not subject.is_new,
        in_progress=not waits_to_start,
        stage=0 if waits_to_start else list(declared.stages).index(subject.stage),
    )


def in_turn(dues: Iterable[Due], in_use: Mapping[str, int], weights: Mapping[str, int]) -> list[Due]:
    """Sort by who gets the next place."""
    found = {due.subject.key: due for due in dues}
    shares = {
        project: Share(in_use.get(f"project:{project}", 0), weight) for project, weight in weights.items()
    }
    return [
        found[candidate.subject] for candidate in order([due.candidate for due in found.values()], shares)
    ]


def is_news(action: Action, last_reasons: Mapping[str, str]) -> bool:
    """Tell whether an action is worth a record: a wait is, when its reason is not the last one written."""
    return action.kind is not ActionKind.WAIT or last_reasons.get(action.subject) != action.reason


def _uses(action: Action) -> dict[str, int]:
    """Return what an action takes: for its job, and for its request."""
    taken = [action.arguments.get(key) for key in ("uses", "holds")]
    return {
        str(name): int(count)  # type: ignore[arg-type]
        for uses in taken
        if isinstance(uses, Mapping)
        for name, count in uses.items()
    }


def _relevant(used: Mapping[str, int], subject: Subject, facts: Mapping[str, Fact]) -> dict[str, int]:
    """Keep of the reservations the ones the decision could see, so that a record stays small."""
    names = [key.removeprefix(f"{LIMIT}/") for key in facts if key.startswith(f"{LIMIT}/")]
    names += [f"{AREA}{subject.repository}/{area}" for area in subject.areas or (UNDECLARED,)]
    return {name: used[name] for name in sorted(names) if name in used}

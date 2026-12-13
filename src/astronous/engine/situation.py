"""One subject, its facts and the free capacity, as the rules of one decision see them. Orders nothing."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from astronous.engine.actions import PLACED
from astronous.engine.facts import (
    LIMIT,
    OFFERS,
    Binding,
    Condition,
    Fact,
    FactDefinition,
    FactStatus,
    JsonValue,
    evaluate,
    settle,
    shared_key,
)
from astronous.engine.flow import Flow, Rule, Stage, SubjectFlow
from astronous.engine.records import encode
from astronous.engine.subjects import Subject

AREA = "area:"
UNDECLARED = "undeclared"


@dataclass
class Capacity:
    """Free capacity during one decision. Reserving here keeps two subjects from taking the same place."""

    definition: FactDefinition
    reserved: Mapping[str, int]
    facts: Mapping[str, Fact]
    now: float
    planned: dict[str, int] = field(default_factory=dict)
    """Taken by this decision. Kept apart, so that `reserved`, which covers every agent, is never copied."""

    def obstacle(self, uses: Mapping[str, int]) -> tuple[str, str]:
        """Return the first resource without room and the reason, or two empty texts."""
        for resource, count in sorted(uses.items()):
            limit, reason = self._limit(resource)
            used = self.reserved.get(resource, 0) + self.planned.get(resource, 0)
            if used + count > limit:
                return resource, reason or f"{resource} is full ({limit:g})"
        return "", ""

    def reserve(self, uses: Mapping[str, int]) -> None:
        for resource, count in uses.items():
            self.planned[resource] = self.planned.get(resource, 0) + count

    def _limit(self, resource: str) -> tuple[float, str]:
        # LIMIT: areas match by exact name; "ui" does not block "ui/menu". The plan must use one level of naming.
        if resource.startswith(AREA):
            undeclared = resource.endswith(f"/{UNDECLARED}")
            return 1, f"{resource} {'is not proven apart' if undeclared else 'overlaps with open work'}"
        fact = settle(self.definition, self.facts.get(shared_key(LIMIT, resource)), None, self.now)
        if fact.status is FactStatus.KNOWN and isinstance(fact.value, int | float):
            return fact.value, f"{resource}: {fact.reason}" if fact.reason else ""
        return 0, f"the limit of {resource} is not known: {fact.reason}"


@dataclass(frozen=True)
class Situation:
    flow: Flow
    subject: Subject
    facts: Mapping[str, Fact]
    now: float
    capacity: Capacity
    _settled: dict[str, Fact] = field(default_factory=dict, compare=False)

    @property
    def stage(self) -> Stage:
        return self.flow.stage(self.subject)

    @property
    def subject_flow(self) -> SubjectFlow:
        return self.flow.subjects[self.subject.kind]

    def read(self, name: str) -> Fact:
        if name not in self._settled:
            definition = self.flow.facts[name]
            collected = self.facts.get(f"{self.subject.key}/{name}")
            self._settled[name] = settle(definition, collected, self._bases(definition), self.now)
        return self._settled[name]

    def items(self, name: str) -> tuple[str, ...]:
        """Return a list fact as names, sorted and once each; empty unless it is known."""
        fact = self.read(name)
        if fact.status is not FactStatus.KNOWN or not isinstance(fact.value, list):
            return ()
        return tuple(sorted({str(item) for item in fact.value}))

    def sort_items(self, name: str) -> None:
        """Read a list fact as `items` from now on, so that its first order changes neither reason nor evidence."""
        self._settled[name] = replace(self.read(name), value=list(self.items(name)))

    def offers(self, job: str) -> Fact:
        collected = self.facts.get(shared_key(OFFERS, job, self.subject.profile))
        return settle(self.flow.facts[OFFERS], collected, None, self.now)

    def holds(self, rule: Rule) -> bool | None:
        """Join the conditions with "and": one false is enough, and an unknown one leaves the rule open."""
        answers = [self._holds(condition) for condition in rule.when]
        if False in answers:
            return False
        return None if None in answers else True

    def basis(self, rule: Rule) -> str:
        """Return what the action of a rule is about, besides the stay: a commit or an episode."""
        for condition in rule.when:
            bound = self.flow.facts[condition.fact].bound
            if bound is Binding.COMMIT:
                return self.subject.commit or "-"
            if bound is Binding.EPISODE:
                return self.read(condition.fact).basis or "-"
        return "-"

    def evidence(self, rule: Rule) -> dict[str, JsonValue]:
        """Return the facts a rule read, in the form its executor receives."""
        found: dict[str, JsonValue] = {}
        for condition in rule.when:
            fact = self.read(condition.fact)
            if fact.status is FactStatus.KNOWN:
                found[condition.fact] = {
                    "value": fact.value,
                    "evidence": fact.evidence,
                    "reason": fact.reason,
                }
        return found

    def explain(self, rule: Rule) -> str:
        return "; ".join(self._describe(condition) for condition in rule.when) or "always"

    def _holds(self, condition: Condition) -> bool | None:
        return evaluate(condition, self.read(condition.fact))

    def _describe(self, condition: Condition) -> str:
        fact = self.read(condition.fact)
        # Encoded, because a mapping inside a list comes back from the journal with its keys in another order.
        value = encode(fact.value) if isinstance(fact.value, list) else fact.value
        text = f"{condition.fact} is {value if fact.status is FactStatus.KNOWN else fact.status}"
        # The first line says why; what may follow is the output of a check, which is for the next builder.
        reason = fact.reason.partition("\n")[0]
        return f"{text} ({reason})" if reason else text

    def _bases(self, definition: FactDefinition) -> frozenset[str] | None:
        subject = self.subject
        match definition.bound:
            case Binding.COMMIT:
                return frozenset({subject.commit} if subject.commit else ())
            case Binding.ROUND:
                return frozenset({f"r{subject.round}"})
            case Binding.ENTRY:
                return frozenset({f"e{subject.entry}"})
            case Binding.WORK:
                return frozenset(work.key for work in subject.open_work)
        return None


def applicable_rules(subject_flow: SubjectFlow, stage: Stage) -> tuple[Rule, ...]:
    """Return the rules that may apply in a stage, in the order they are tried."""
    if stage.ended:
        return stage.rules
    always = tuple(rule for rule in subject_flow.always if stage.name not in rule.excluded)
    return (*always, *stage.rules)


def subject_facts(flow: Flow, subject: Subject) -> tuple[str, ...]:
    """Return the keys of the facts about a subject that its present stage may read, sorted."""
    stage = flow.stage(subject)
    names: set[str] = set()
    for rule in (*applicable_rules(flow.subjects[subject.kind], stage), *stage.notices):
        names |= {condition.fact for condition in rule.when} | {rule.each, rule.returned}
    if not subject.open_work:
        names -= {name for name in names if name and flow.facts[name].bound is Binding.WORK}
    return tuple(sorted(f"{subject.key}/{name}" for name in names if name))


def required_facts(flow: Flow, subject: Subject) -> frozenset[str]:
    """Return every fact to collect before deciding about a subject, except the limits behind the offers."""
    offers = {
        shared_key(OFFERS, rule.job, subject.profile)
        for rule in flow.stage(subject).rules
        if rule.do in PLACED
    }
    return frozenset(subject_facts(flow, subject)) | offers


def required_limits(facts: Mapping[str, Fact]) -> frozenset[str]:
    """Return the limits to collect once the offers are known."""
    resources: set[str] = set()
    for key, fact in facts.items():
        if key.startswith(f"{OFFERS}/") and isinstance(fact.value, list):
            for offer in fact.value:
                uses = offer.get("uses") if isinstance(offer, Mapping) else None
                resources |= set(uses) if isinstance(uses, Mapping) else set()
    return frozenset(shared_key(LIMIT, resource) for resource in resources)

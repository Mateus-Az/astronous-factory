"""The declared flow as immutable values: stages, rules, facts and limits. `flow_parser` reads it from YAML."""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from astronous.engine.actions import ActionKind
from astronous.engine.facts import Condition, FactDefinition
from astronous.engine.subjects import Subject

DEFAULT_FLOW = Path(__file__).with_name("flows") / "default.yaml"
ALERT = "alert"
"""Value of `on_exhausted` that keeps the subject where it is and tells a person."""
WATCHING = "watching"
"""The only stage of a watched subject."""


@dataclass(frozen=True)
class Limits:
    subjects_per_cycle: int
    reworks: int
    moves_without_person: int
    attempts: int
    """Tries of a move, or of a clean-up of something watched. Stages declare their own for jobs."""
    retry_first: float
    retry_max: float
    lease_grace: float
    recheck: float
    """Longest wait without looking again, in case a wake-up was lost."""
    fast_failures: int = 0
    """Runs of one account that fail the same way in a row before it is paused; 0 never pauses."""
    fast_failure: float = 60.0
    """A run that fails sooner than this many seconds counts for `fast_failures`."""


@dataclass(frozen=True)
class Rule:
    """When every condition is true, do something, move, or both."""

    id: str
    when: tuple[Condition, ...] = ()
    to: str = ""
    do: ActionKind | None = None
    job: str = ""
    """What to do: the job to run, the topic of a message, or the purpose of a question."""
    each: str = ""
    """A list fact; the job is done once for each item."""
    returned: str = ""
    """A list fact naming the members that go to rework when the batch moves."""
    exclusive_areas: bool = False
    """The job edits the areas of the subject, so nobody else may edit them meanwhile."""
    excluded: tuple[str, ...] = ()
    """Stages where an `always` rule does not apply."""
    after: float = 0.0
    """For a notice: seconds in the stage before it applies."""


@dataclass(frozen=True)
class Stage:
    name: str
    rules: tuple[Rule, ...] = ()
    notices: tuple[Rule, ...] = ()
    deadline: float = 0.0
    attempts: int = 0
    on_exhausted: str = ""
    follows: str = ""
    """Kind of subject that moves this one; the stage decides nothing by itself."""
    members_at: str = ""
    """Stage the members of a batch enter together with it."""
    landed: bool = False
    """The work is on its target, so nothing leads back from here and no other work waits for this one."""
    ended: bool = False


@dataclass(frozen=True)
class SubjectFlow:
    kind: str
    stages: Mapping[str, Stage]
    initial: str = WATCHING
    escalation: str = ""
    rework: str = ""
    always: tuple[Rule, ...] = ()


@dataclass(frozen=True)
class Flow:
    limits: Limits
    people: Mapping[str, tuple[str, ...]]
    facts: Mapping[str, FactDefinition]
    subjects: Mapping[str, SubjectFlow]
    source: str
    """The exact text it was read from, kept so that an old decision can be replayed."""

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.source.encode()).hexdigest()

    def stage(self, subject: Subject) -> Stage:
        return self.subjects[subject.kind].stages[subject.stage]

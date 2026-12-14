"""The values that cross the parts of an evaluation. No behavior beyond what follows from the fields."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.quality.evaluation.trees import Tree


class Decision(StrEnum):
    """What the agent says it did with the request."""

    DONE = "done"
    QUESTION = "question"
    ALREADY_DONE = "already_done"
    SPLIT = "split"


class Ending(StrEnum):
    """How the agent stopped. `UNAVAILABLE` says nothing about the agent, so it is never counted."""

    FINISHED = "finished"
    TIMED_OUT = "timed_out"
    CRASHED = "crashed"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Check:
    """One requirement of a case. Exactly one of the fields after `name` is set."""

    name: str
    command: tuple[str, ...] = ()
    timeout_s: float = 60.0
    decision: tuple[str, ...] = ()
    changed_within: tuple[str, ...] | None = None
    answer_matches: str = ""
    minimum_parts: int = 0
    judge: str = ""


@dataclass(frozen=True)
class Solution:
    """A known answer to a case, used to prove that the checks accept the good and refuse the bad."""

    name: str
    good: bool
    decision: str
    text: str
    parts: tuple[str, ...]
    tree: Tree
    deleted: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    name: str
    summary: str
    request: str
    project: Tree
    setup: tuple[tuple[str, ...], ...]
    check_files: Tree
    checks: tuple[Check, ...]
    solutions: tuple[Solution, ...]
    fingerprint: str
    """Covers everything that can change a result; not the summary or the solutions."""

    @property
    def needs_judge(self) -> bool:
        return any(check.judge for check in self.checks)


@dataclass(frozen=True)
class Task:
    """One piece of work for an agent: the request of a case inside a prepared folder."""

    case: Case
    repetition: int
    folder: Path
    request: str


@dataclass(frozen=True)
class AgentAnswer:
    ending: Ending
    decision: str = ""
    text: str = ""
    parts: tuple[str, ...] = ()
    cost: float | None = None
    """None when the agent did not report it; the campaign then charges its limit per run."""
    detail: str = ""


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str = ""
    judged: bool = False
    """True when a model decided. It counts only while its agreement with people is proved."""


@dataclass(frozen=True)
class RunResult:
    run_id: str
    case: str
    repetition: int
    ending: str
    decision: str
    answer: str
    checks: tuple[CheckResult, ...]
    changed: tuple[str, ...]
    changes: str
    cost: float
    cost_reported: bool
    duration_s: float
    detail: str = ""

    def passed(self, *, count_judge: bool) -> bool:
        """Tell whether the run met its case; a judged check is left out unless the judge is trusted."""
        return self.ending == Ending.FINISHED and all(
            check.passed for check in self.checks if count_judge or not check.judged
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "RunResult":
        """Rebuild a stored result.

        Raises:
            StateError: A field is missing or unknown.
        """
        try:
            fields = dict(value)
            fields["checks"] = tuple(CheckResult(**check) for check in fields["checks"])
            fields["changed"] = tuple(fields["changed"])
            return cls(**fields)
        except (KeyError, TypeError, ValueError) as error:
            raise StateError(
                f"a stored run has another format ({error}); remove its file to repeat it"
            ) from error

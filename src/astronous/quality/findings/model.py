"""Values that cross the findings module. Holds no rule beyond what a value says about itself."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

CONFIRMED = "confirmed"
PERSON = "person"
INCONCLUSIVE = "inconclusive"
PREEXISTING = "preexisting"
REPEATED = "repeated"
REJECTED = "rejected"
REFUSED = "refused"
JOINED = "joined"

STATUSES = (CONFIRMED, PERSON, INCONCLUSIVE, PREEXISTING, REPEATED, REJECTED, REFUSED)
"""Strongest first: a group of duplicates takes the strongest answer among its proofs."""

APPROVE, CHANGES, DOUBT = "APPROVE", "CHANGES", "DOUBT"


@dataclass(frozen=True)
class Review:
    """What one reviewer answered: `raw` is its whole output, in the verdict format of its role."""

    role: str
    provider: str
    raw: str


@dataclass(frozen=True)
class Finding:
    reviewer: str
    provider: str
    severity: str
    reach: str
    axis: str
    file: str
    line: int
    problem: str
    fix: str
    anchor_kind: str
    anchor: str
    false_delivery: bool = False
    reached_from: str = ""
    """`path:line` of a changed line that makes an older problem reachable."""

    @property
    def blocking(self) -> bool:
        return self.false_delivery or (self.severity == "high" and self.reach == "default")

    @property
    def owed_by_change(self) -> bool:
        """Tell whether the request itself promised this, so its age on the base is no excuse."""
        return self.false_delivery or "criterion" in (self.axis, self.anchor_kind)


@dataclass(frozen=True)
class Change:
    """What a commit changes against its base. `files` maps each path to the line ranges it touches."""

    commit: str
    base: str
    files: Mapping[str, tuple[tuple[int, int], ...]]
    changed_lines: int

    def touches(self, path: str, line: int, distance: int = 0) -> bool:
        """Tell whether a changed line of `path` is within `distance` of `line`; line 0 means the whole file."""
        ranges = self.files.get(path)
        if ranges is None or line == 0:
            return ranges is not None
        return any(first - distance <= line <= last + distance for first, last in ranges)


@dataclass(frozen=True)
class Assessment:
    """The answer about one proof. Equal `evidence` means the same facts were seen again."""

    status: str
    reason: str
    evidence: str
    by: str = "code"


@dataclass(frozen=True)
class Member:
    """One reviewer's copy of a finding, kept to measure reviewers and to recognize the finding later."""

    reviewer: str
    provider: str
    status: str
    reason: str
    evidence: str
    key: str
    problem: str


@dataclass(frozen=True)
class Item:
    """One problem after duplicates were joined, with its final status in this round."""

    id: str
    status: str
    blocking: bool
    reason: str
    by: str
    finding: Finding
    members: tuple[Member, ...]


@dataclass(frozen=True)
class Opinion:
    """The outcome of asking another provider. An empty verdict means nobody could answer."""

    purpose: str
    asked_because: str
    provider: str
    verdict: str
    reason: str


@dataclass(frozen=True)
class Disagreement:
    role: str
    verdicts: Mapping[str, str]
    settled: str


@dataclass(frozen=True)
class Outcome:
    """The result of a round. Only `for_builder` goes back to the agent that builds."""

    request: str
    commit: str
    verdict: str
    reasons: tuple[str, ...]
    items: tuple[Item, ...]
    second_opinion: Opinion | None = None
    disagreements: tuple[Disagreement, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        document = asdict(self)
        document["for_builder"] = [
            {"id": item.id, "blocking": item.blocking, "proof_result": item.reason, **asdict(item.finding)}
            for item in self.items
            if item.status == CONFIRMED
        ]
        return document

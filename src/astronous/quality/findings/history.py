"""What earlier rounds say about a finding. Pure: rounds in, answers out."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.quality.findings.model import CONFIRMED, PERSON, REJECTED, REPEATED

Round = Mapping[str, Any]
"""One stored `Outcome.to_dict()`."""


@dataclass(frozen=True)
class History:
    """The rounds of a request before the commit under review, and the evidence a person closed."""

    rounds: Sequence[Round] = ()
    answered: Collection[str] = ()

    def closed_evidence(self) -> frozenset[str]:
        """Return the evidence that already got an answer. The same evidence does not open the finding again."""
        rejected = (
            member["evidence"]
            for member in _members(self.rounds)
            if member["status"] in (REJECTED, REPEATED) and member["evidence"]
        )
        return frozenset(self.answered) | frozenset(rejected)

    def failures(self, keys: Collection[str]) -> int:
        """Count the commits where a blocking finding with one of `keys` stood."""
        commits = {
            past["commit"]
            for past in self.rounds
            for item in past["items"]
            if item["blocking"]
            and item["status"] in (CONFIRMED, PERSON)
            and any(member["key"] in keys for member in item["members"])
        }
        return len(commits)


def _members(rounds: Iterable[Round]) -> Iterable[Mapping[str, Any]]:
    return (member for past in rounds for item in past["items"] for member in item["members"])

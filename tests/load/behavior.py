"""How long each simulated job takes and how it ends. Pure: the same seed and job always give the same answer."""

import random
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from astronous.adapters import Cause
from astronous.worker.model import Outcome, answered, failed
from tests.load.truth import make_commit

_SECONDS = {"gate": (1, 5), "tests": (2, 4), "evidence": (1, 3), "assemble": (0.5, 1.5), "isolate": (2, 4)}
_QUICK = (0.05, 0.3)
_REVIEW_SHARE = 0.25
"""A reviewer takes this part of the time of a builder."""


@dataclass(frozen=True)
class Habits:
    seed: int = 1
    agent_s: float = 30.0
    """Mean time of a builder; each one takes between two thirds and four thirds of it."""
    dying: float = 0.05
    rejecting: float = 0.05
    failing: float = 0.02
    """Part of the gates and of the batch tests that find a defect."""


@dataclass(frozen=True)
class Play:
    seconds: float
    outcome: Outcome


def play(habits: Habits, claimed: Mapping[str, Any]) -> Play:
    """Decide the end of one attempt."""
    spec, key = claimed["spec"], str(claimed["key"])
    chance = random.Random(f"{habits.seed}/{key}")
    if spec["kind"] != "agent":
        low, high = _SECONDS.get(spec["job"], _QUICK)
        return Play(chance.uniform(low, high), _finish_command(habits, spec, key, chance))
    is_builder = spec["access"] == "write"
    seconds = habits.agent_s * chance.uniform(2 / 3, 4 / 3) * (1 if is_builder else _REVIEW_SHARE)
    if chance.random() < habits.dying:
        return Play(seconds * chance.random(), failed(Cause.CRASH, "the agent died"))
    if is_builder:
        return Play(seconds, answered(Cause.OK, {"status": "delivered"}, commit=make_commit(key)))
    if chance.random() < habits.rejecting:
        return Play(seconds, answered(Cause.OK, {"verdict": "changes", "findings": ["it has a defect"]}))
    return Play(seconds, answered(Cause.OK, {"verdict": "approve", "findings": []}))


def _finish_command(habits: Habits, spec: Mapping[str, Any], key: str, chance: random.Random) -> Outcome:
    if spec["job"] in ("gate", "tests") and chance.random() < habits.failing:
        return answered(Cause.EXIT, {"reason": "a check is red"})
    if spec["kind"] == "assemble":
        return answered(Cause.OK, {"result": "passed"}, commit=make_commit(key))
    if spec["kind"] == "isolate":
        culprit = chance.choice(spec["members"])["id"]
        return answered(Cause.OK, {"result": "found", "culprits": [culprit]})
    return answered(Cause.OK, {"steps": []})

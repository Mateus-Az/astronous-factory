"""The port to a model that judges what code cannot, and the measure of how far people agree with it.

A judge has no say until people labelled enough of the same answers and agreed with it beyond chance.
"""

import json
import sys
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from astronous.common import files
from astronous.common.errors import AdapterError, ConfigError
from astronous.quality.evaluation import process
from astronous.quality.evaluation.agents import environment, fill, json_objects
from astronous.quality.evaluation.fields import Fields
from astronous.quality.evaluation.model import RunResult

_LABEL_KEYS = frozenset({"run", "check", "passed"})


@dataclass(frozen=True)
class Question:
    question: str
    request: str
    answer: str
    changes: str


@dataclass(frozen=True)
class Judgement:
    passed: bool
    reason: str
    cost: float = 0.0


class Judge(Protocol):
    """Answers one yes or no question about a finished run.

    `identity` changes whenever the model or its instructions change. `judge` raises AdapterError when
    there is no usable answer.
    """

    @property
    def identity(self) -> str: ...

    def judge(self, question: Question, stop: threading.Event) -> Judgement: ...


@dataclass(frozen=True)
class CommandJudge:
    """Gives a program the question as JSON on standard input and reads `{"passed": true, "reason": ""}`."""

    command: tuple[str, ...]
    identity: str
    folder: Path
    pass_environment: tuple[str, ...] = ()
    timeout_s: float = 300.0

    def judge(self, question: Question, stop: threading.Event) -> Judgement:
        ended = process.run(
            process.Program(
                argv=fill(self.command, {"folder": str(self.folder), "python": sys.executable}),
                folder=self.folder,
                environment=environment(self.pass_environment),
                timeout_s=self.timeout_s,
                input=json.dumps(vars(question), ensure_ascii=False),
                stop=stop,
            )
        )
        answers = [value for value in json_objects(ended.output) if isinstance(value.get("passed"), bool)]
        if ended.returncode != 0 or not answers:
            raise AdapterError(
                f"the judge gave no answer: {ended.limit or ended.error_output.strip()[-300:]}"
            )
        cost = answers[-1].get("cost", 0.0)
        is_cost = isinstance(cost, int | float) and cost >= 0
        return Judgement(
            answers[-1]["passed"], str(answers[-1].get("reason", ""))[:2000], cost if is_cost else 0.0
        )


@dataclass(frozen=True)
class Label:
    """What a person says about one judged check of one run."""

    run: str
    check: str
    passed: bool


@dataclass(frozen=True)
class Agreement:
    labels: int
    share: float
    """How often the judge and the person said the same."""
    kappa: float
    """The same, after removing what chance alone would give; 1 is full agreement and 0 is chance."""
    trusted: bool


def read_labels(path: Path) -> tuple[Label, ...]:
    """Read the labels people wrote; a missing file is no label.

    Raises:
        ConfigError: An entry is malformed, or one check of one run has two labels.
    """
    content = files.read_yaml(path, [])
    if not isinstance(content, list):
        raise ConfigError(f"{path}: must be a list of labels with run, check and passed")
    labels = {}
    for index, value in enumerate(content):
        label = _label(f"{path}[{index}]", value)
        if (label.run, label.check) in labels:
            raise ConfigError(f"{path}[{index}]: {label.run} {label.check} already has a label")
        labels[label.run, label.check] = label
    return tuple(labels.values())


def measure(
    results: Iterable[RunResult], labels: Iterable[Label], minimum_labels: int, minimum_kappa: float
) -> Agreement:
    """Compare the judge with people on the checks both decided (Cohen's kappa)."""
    judged = {
        (run.run_id, check.name): check.passed for run in results for check in run.checks if check.judged
    }
    pairs = [
        (judged[label.run, label.check], label.passed)
        for label in labels
        if (label.run, label.check) in judged
    ]
    if not pairs:
        return Agreement(0, 0.0, 0.0, False)
    share = sum(judge == person for judge, person in pairs) / len(pairs)
    judge_yes, person_yes = (sum(side) / len(pairs) for side in zip(*pairs, strict=True))
    chance = judge_yes * person_yes + (1 - judge_yes) * (1 - person_yes)
    # Without one "no" from either side nothing shows that the judge can tell them apart.
    kappa = (share - chance) / (1 - chance) if chance < 1 else 0.0
    return Agreement(len(pairs), share, kappa, len(pairs) >= minimum_labels and kappa >= minimum_kappa)


def _label(where: str, value: Mapping[str, Any]) -> Label:
    fields = Fields(where, value, _LABEL_KEYS)
    passed = fields.raw("passed")
    if not isinstance(passed, bool):
        raise fields.error("passed", "must be true or false")
    return Label(fields.text("run"), fields.text("check"), passed)

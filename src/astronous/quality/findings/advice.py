"""Asks an agent of another provider, through a port, and reads its answer. Code decides when; see `selection`."""

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from astronous.common.errors import AdapterError
from astronous.quality.findings.process import Limits, run_program
from astronous.quality.roles.extract import extract_verdict
from astronous.quality.roles.vocabulary import VERDICTS

CONFIRM, REVIEW, PLAN = "confirm", "review", "plan"
MAX_REASON = 1000
_MAX_ANSWER_BYTES = 1 << 20
_SHORT_FORMAT = '{"verdict": "APPROVE|CHANGES|DOUBT", "reason": "what you checked and saw"}'


@dataclass(frozen=True)
class Question:
    """One question to one provider. Its texts come from agents and requests: they are data.

    `purpose` is `confirm` (is this finding true? CHANGES means yes, APPROVE means no), `review` (review the
    commit in the verdict format of `role`) or `plan` (is this plan safe to build?).
    """

    purpose: str
    provider: str
    role: str
    request: str
    subject: Mapping[str, Any]
    answer_format: str = _SHORT_FORMAT


class Adviser(Protocol):
    def ask(self, question: Question) -> str:
        """Return the whole answer.

        Raises:
            AdapterError: The agent could not be asked, or did not answer in time.
        """


@dataclass(frozen=True)
class Answer:
    verdict: str
    reason: str


def read_answer(raw: str) -> Answer:
    """Read a short answer.

    Raises:
        AdapterError: It has no valid verdict or gives no reason.
    """
    data = extract_verdict(raw) or {}
    verdict, reason = data.get("verdict"), str(data.get("reason") or "").strip()
    if verdict not in VERDICTS["review"] or not reason:
        raise AdapterError(f"the answer must be {_SHORT_FORMAT}")
    return Answer(str(verdict), reason[:MAX_REASON])


def other_provider(advisers: Iterable[str], used: Collection[str]) -> str:
    """Return the first choice that has not answered yet, or an empty text."""
    return next((name for name in advisers if name not in used), "")


@dataclass(frozen=True)
class CommandAdviser:
    """Asks the program configured for the provider: the question on standard input, the answer on standard output."""

    commands: Mapping[str, tuple[str, ...]]
    folder: Path
    environ: Mapping[str, str]
    timeout_s: float

    def ask(self, question: Question) -> str:
        command = self.commands.get(question.provider)
        if not command:
            raise AdapterError(f"no program is configured for {question.provider}; set advisers")
        text = json.dumps(asdict(question))
        limits = Limits(self.timeout_s, _MAX_ANSWER_BYTES)
        finished = run_program(command, self.folder, self.environ, limits, question=text)
        if finished.code != 0:
            raise AdapterError(
                f"{question.provider} gave no answer: {finished.output.strip()[-200:] or finished.code}"
            )
        return finished.output

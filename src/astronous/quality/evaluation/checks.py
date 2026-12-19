"""Applies the checks of a case to what the agent left. Code decides all it can; the judge port gets the rest."""

import re
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import AdapterError
from astronous.quality.evaluation import process
from astronous.quality.evaluation.agents import environment, fill
from astronous.quality.evaluation.judge import Judge, Question
from astronous.quality.evaluation.model import AgentAnswer, Case, Check, CheckResult
from astronous.quality.evaluation.trees import matches_any

TOOL_VARIABLES = ("PATH", "HOME", "LANG", "TMPDIR")
_DETAIL = 1000


class JudgeUnavailableError(AdapterError):
    """The judge gave no answer, so the run cannot count for or against the agent."""


@dataclass(frozen=True)
class Work:
    """A finished run, ready to be checked. The check files are already in the folder."""

    case: Case
    folder: Path
    answer: AgentAnswer
    changed: tuple[str, ...]
    changes: str


def run_tool(
    command: Sequence[str], folder: Path, timeout_s: float, stop: threading.Event
) -> process.Finished:
    """Run a setup or check command of a case; `{python}` is the interpreter running the evaluation."""
    variables = environment(TOOL_VARIABLES) | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"}
    argv = fill(tuple(command), {"python": sys.executable})
    return process.run(process.Program(argv, folder, variables, timeout_s, stop=stop))


def apply_checks(
    work: Work, judge: Judge | None, stop: threading.Event
) -> tuple[tuple[CheckResult, ...], float]:
    """Return every check result in the order of the case, and what the judge cost.

    Raises:
        AdapterError: A program of the case is not installed.
        JudgeUnavailableError: The judge gave no answer.
    """
    results = []
    cost = 0.0
    for check in work.case.checks:
        if not check.judge:
            results.append(_decide(check, work, stop))
        elif judge:
            question = Question(check.judge, work.case.request, work.answer.text, work.changes)
            try:
                judgement = judge.judge(question, stop)
            except AdapterError as error:
                raise JudgeUnavailableError(str(error)) from error
            cost += judgement.cost
            results.append(CheckResult(check.name, judgement.passed, judgement.reason, judged=True))
    return tuple(results), cost


def _decide(check: Check, work: Work, stop: threading.Event) -> CheckResult:
    if check.command:
        return _run_command(check, work, stop)
    if check.decision:
        passed = work.answer.decision in check.decision
        return CheckResult(check.name, passed, f"the agent decided {work.answer.decision or 'nothing'!r}")
    if check.changed_within is not None:
        outside = [path for path in work.changed if not matches_any(path, check.changed_within)]
        return CheckResult(check.name, not outside, _cut("changed " + ", ".join(outside)) if outside else "")
    if check.answer_matches:
        said = "\n".join((work.answer.text, *work.answer.parts))
        return CheckResult(check.name, bool(re.search(check.answer_matches, said)), _cut(said))
    count = len(set(work.answer.parts))
    return CheckResult(check.name, count >= check.minimum_parts, f"{count} different parts")


def _run_command(check: Check, work: Work, stop: threading.Event) -> CheckResult:
    try:
        ended = run_tool(check.command, work.folder, check.timeout_s, stop)
    except AdapterError as error:
        if "/" not in check.command[0]:
            raise
        return CheckResult(check.name, False, str(error))  # The agent removed a program of the project.
    detail = ended.limit or (ended.error_output or ended.output).strip()
    return CheckResult(check.name, ended.returncode == 0, "" if ended.returncode == 0 else _cut(detail))


def _cut(text: str) -> str:
    return text if len(text) <= _DETAIL else "..." + text[-_DETAIL:]

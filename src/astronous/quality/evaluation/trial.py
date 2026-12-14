"""One run of one case: prepare a fresh folder, let the agent work, check the result, remove the folder."""

import os
import shutil
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.quality.evaluation import process
from astronous.quality.evaluation.agents import Agent
from astronous.quality.evaluation.checks import JudgeUnavailableError, Work, apply_checks, run_tool
from astronous.quality.evaluation.judge import Judge
from astronous.quality.evaluation.model import AgentAnswer, Case, CheckResult, Ending, RunResult, Task
from astronous.quality.evaluation.trees import changed_paths, describe_changes, fingerprints

SETUP_TIMEOUT_S = 600.0
_MAX_CHANGED = 1000
_GIT_IDENTITY = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "evaluation",
    "GIT_AUTHOR_EMAIL": "evaluation@example.com",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
    "GIT_COMMITTER_NAME": "evaluation",
    "GIT_COMMITTER_EMAIL": "evaluation@example.com",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
}


@dataclass(frozen=True)
class Bench:
    """What every run of a campaign shares."""

    work_folder: Path
    instructions: str
    ignored_names: tuple[str, ...]
    run_cost_limit: float
    """Charged when an agent does not report its cost: an unknown cost is never free."""
    monotonic: Callable[[], float]
    judge: Judge | None = None
    stop: threading.Event = field(default_factory=threading.Event)


def run_trial(bench: Bench, agent: Agent, case: Case, repetition: int, run_id: str) -> RunResult:
    """Run once and return the result. The folder is gone afterwards, whatever happened.

    Raises:
        ConfigError: The setup of the case failed, which says nothing about the agent.
        AdapterError: A program could not be started.
        Stopped: The campaign was interrupted.
    """
    bench.work_folder.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"{case.name}-", dir=bench.work_folder))
    try:
        return _run_in(folder, bench, agent, Task(case, repetition, folder, _request(bench, case)), run_id)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _run_in(folder: Path, bench: Bench, agent: Agent, task: Task, run_id: str) -> RunResult:
    case = task.case
    _prepare(folder, case, bench)
    before = fingerprints(folder, bench.ignored_names)
    started = bench.monotonic()
    answer = agent.run(task, bench.stop)
    duration = bench.monotonic() - started
    changed = changed_paths(before, fingerprints(folder, bench.ignored_names))
    changes = describe_changes(case.project, folder, changed)
    checks: tuple[CheckResult, ...] = ()
    cost = _cost(answer, bench)
    if answer.ending == Ending.FINISHED:
        case.check_files.place(folder)
        try:
            work = Work(case, folder, answer, changed, changes)
            checks, judge_cost = apply_checks(work, bench.judge, bench.stop)
            cost += judge_cost
        except JudgeUnavailableError as error:
            answer = replace(answer, ending=Ending.UNAVAILABLE, detail=str(error))
    return RunResult(
        run_id=run_id,
        case=case.name,
        repetition=task.repetition,
        ending=answer.ending,
        decision=answer.decision,
        answer="\n".join((answer.text, *(f"- {part}" for part in answer.parts))).strip(),
        checks=checks,
        changed=changed[:_MAX_CHANGED],
        changes=changes,
        cost=cost,
        cost_reported=answer.cost is not None,
        duration_s=round(duration, 3),
        detail=answer.detail,
    )


def _prepare(folder: Path, case: Case, bench: Bench) -> None:
    case.project.place(folder)
    for command in case.setup:
        ended = run_tool(command, folder, SETUP_TIMEOUT_S, bench.stop)
        if ended.returncode != 0:
            reason = ended.limit or ended.error_output.strip()[-300:]
            raise ConfigError(f"case {case.name}: setup {' '.join(command)!r} failed: {reason}")
    if shutil.which("git") and not (folder / ".git").exists():
        _commit(folder, bench)


def _commit(folder: Path, bench: Bench) -> None:
    """Give the agent a clean repository with one commit, because most agents expect one."""
    variables = {"PATH": os.environ.get("PATH", os.defpath), **_GIT_IDENTITY}
    for arguments in (
        ("init", "--quiet", "--template=", "--initial-branch=main"),
        ("add", "--all", "--force"),
        ("commit", "--quiet", "--allow-empty", "--message=Start"),
    ):
        command = ("git", "-c", "gc.auto=0", *arguments)
        ended = process.run(process.Program(command, folder, variables, SETUP_TIMEOUT_S, stop=bench.stop))
        if ended.returncode != 0:
            raise ConfigError(f"git {arguments[0]} failed in a prepared folder: {ended.error_output[-300:]}")


def _request(bench: Bench, case: Case) -> str:
    return f"{case.request.strip()}\n\n{bench.instructions.strip()}\n"


def _cost(answer: AgentAnswer, bench: Bench) -> float:
    if answer.cost is not None:
        return answer.cost
    return 0.0 if answer.ending == Ending.UNAVAILABLE else bench.run_cost_limit

"""Proves that a case can tell a good answer from a bad one before any agent is paid to try it."""

from dataclasses import dataclass, replace

from astronous.quality.evaluation.agents import apply_solution
from astronous.quality.evaluation.model import AgentAnswer, Case, RunResult, Solution, Task
from astronous.quality.evaluation.trial import Bench, run_trial


@dataclass(frozen=True)
class Proof:
    case: str
    problems: tuple[str, ...]
    solutions: int


@dataclass(frozen=True)
class _OneSolution:
    solution: Solution

    def run(self, task: Task, stop: object) -> AgentAnswer:
        return apply_solution(self.solution, task.folder)


def prove(case: Case, bench: Bench) -> Proof:
    """Run every known solution: the good must pass, the bad must fail, and each check must refuse something.

    Judged checks are left out; people measure those.
    """
    problems = [
        f"has no {kind} solution in solutions.yaml"
        for kind, wanted in (("good", True), ("bad", False))
        if not any(item.good == wanted for item in case.solutions)
    ]
    refused: set[str] = set()
    for solution in case.solutions:
        result = run_trial(
            replace(bench, judge=None), _OneSolution(solution), case, 1, f"proof/{solution.name}"
        )
        failed = [check for check in result.checks if not check.passed]
        refused |= {check.name for check in failed}
        problems += _unexpected(solution, result)
    idle = [check.name for check in case.checks if not check.judge and check.name not in refused]
    if any(not item.good for item in case.solutions):
        problems += [
            f"no bad solution fails the check {name!r}, so nothing shows that it works" for name in idle
        ]
    return Proof(case.name, tuple(problems), len(case.solutions))


def _unexpected(solution: Solution, result: RunResult) -> list[str]:
    if result.passed(count_judge=False) == solution.good:
        return []
    if not solution.good:
        return [f"the bad solution {solution.name!r} passes every check"]
    failed = "; ".join(f"{check.name}: {check.detail[-300:]}" for check in result.checks if not check.passed)
    return [f"the good solution {solution.name!r} fails: {failed}"]

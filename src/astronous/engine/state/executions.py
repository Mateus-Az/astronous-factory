"""Who works on a request: start, finish, machine failure and recovery, as pure functions."""

from collections.abc import Set
from dataclasses import dataclass, replace

from astronous.common.errors import StateError
from astronous.engine.state.model import Execution, ExecutionStatus, Facts, Request
from astronous.engine.state.settings import Settings

FILE_CLOCK_LAG_S = 0.01
"""File times come from a clock that may trail the system clock by one kernel tick."""


@dataclass(frozen=True)
class Failure:
    """A failure of the machine around the work: quota, network, crash, time limit."""

    role: str
    reason: str = ""


def running_roles(request: Request, alive: Set[str]) -> list[str]:
    return [
        role
        for role, execution in request.executions.items()
        if execution.status == ExecutionStatus.RUNNING and execution.handle in alive
    ]


def lost_roles(request: Request, alive: Set[str]) -> list[str]:
    """Return the roles recorded as running whose worker is gone."""
    return [
        role
        for role, execution in request.executions.items()
        if execution.status == ExecutionStatus.RUNNING and execution.handle not in alive
    ]


def unfinished_roles(request: Request) -> list[str]:
    return [
        role for role, execution in request.executions.items() if execution.status != ExecutionStatus.FINISHED
    ]


def start_execution(settings: Settings, request: Request, execution: Execution, facts: Facts) -> Request:
    """Record who started to work. A role has one live execution at a time."""
    _require_working_stage(settings, request)
    if execution.handle not in facts.alive:
        raise StateError(f"{execution.role}: the worker {execution.handle!r} is not running")
    previous = request.executions.get(execution.role, Execution(execution.role, ExecutionStatus.LOST))
    _require_stopped(previous, facts)
    started = replace(
        execution, started_at=facts.now, infrastructure_failures=previous.infrastructure_failures
    )
    return _with_execution(request, started)


def finish_execution(settings: Settings, request: Request, role: str, facts: Facts) -> Request:
    """Record a clean end, which also clears the count of machine failures."""
    _require_working_stage(settings, request)
    execution = request.executions.get(role)
    if not execution or execution.status != ExecutionStatus.RUNNING:
        raise StateError(f"{role} has no open execution in {request.id}; start it before finishing it")
    _require_stopped(execution, facts)
    finished = replace(
        execution, status=ExecutionStatus.FINISHED, handle="", infrastructure_failures=0, retry_after=0.0
    )
    return _with_execution(request, finished)


def record_failure(settings: Settings, request: Request, failure: Failure, facts: Facts) -> Request:
    """Keep the stage and wait twice as long after each failure in a row.

    The quality of the work is not in question, so this counts no rework. The role may be new: a machine can fail
    before any execution starts.
    """
    _require_working_stage(settings, request)
    execution = request.executions.get(failure.role, Execution(failure.role, ExecutionStatus.FAILED))
    _require_stopped(execution, facts)
    failures = execution.infrastructure_failures + 1
    delay = min(settings.retry_delay_s * 2 ** (failures - 1), settings.retry_delay_max_s)
    failed = replace(
        execution,
        status=ExecutionStatus.FAILED,
        handle="",
        reason=failure.reason,
        infrastructure_failures=failures,
        retry_after=facts.now + delay,
    )
    return _with_execution(request, failed)


def recover(request: Request, facts: Facts) -> Request:
    """Mark the executions whose worker is gone; what they left on disk becomes a draft."""
    lost = lost_roles(request, facts.alive)
    if not lost:
        return request
    executions = dict(request.executions)
    for role in lost:
        executions[role] = replace(executions[role], status=ExecutionStatus.LOST, handle="")
    # The clock may have been set back since the stage began; what was already too old stays so.
    cutoff = max(request.evidence_after, facts.now + FILE_CLOCK_LAG_S)
    return replace(request, executions=executions, evidence_after=cutoff)


def _require_working_stage(settings: Settings, request: Request) -> None:
    if not settings.stages[request.stage].runs_agents:
        raise StateError(f"{request.id} is in {request.stage}, where nothing runs")


def _require_stopped(execution: Execution, facts: Facts) -> None:
    if execution.status == ExecutionStatus.RUNNING and execution.handle in facts.alive:
        raise StateError(
            f"{execution.role} is still running ({execution.handle}) and may write its result again"
        )


def _with_execution(request: Request, execution: Execution) -> Request:
    return replace(request, executions={**request.executions, execution.role: execution})

"""The rules: recent steps in, one verdict out. Pure; the caller supplies time, git facts and stored counts.

It does not read or write files and never stops a process. Four rules can fire at once and the strictest wins:
same call without progress, same error in a row, no change in the worktree, worktree deleted.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from astronous.safety.loop_guard.config import Config
from astronous.safety.loop_guard.memory import ChangeMark, Memory
from astronous.safety.loop_guard.model import SEVERITY, Action, Kind, Step, Verdict, Worktree

# A wait seen among the last steps suspends the "no change" rule: the agent is queued, not stuck.
RECENT_WAIT_STEPS = 5


@dataclass(frozen=True)
class Observation:
    """What the caller knows at the moment of the check."""

    now: float
    next_call: Step | None = None
    read_only: bool = False
    waiting: bool = False
    worktree: Worktree | None = None
    prior_cycles: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Signal:
    kind: Kind
    action: Action
    repetitions: int
    reason: str
    call: str | None = None
    result: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class Evaluation:
    verdict: Verdict
    memory: Memory
    new_cycle_error: str | None = None


def evaluate(steps: Sequence[Step], memory: Memory, observation: Observation, config: Config) -> Evaluation:
    """Apply every rule to the recent steps and return the strictest verdict with the updated memory."""
    window = tuple(steps[-config.window :])
    mark = _track_change(window, memory, observation)
    memory = replace(memory, change=mark, worktree_seen=memory.worktree_seen or _exists(observation))
    signals = [
        *_same_call(window, observation, config),
        *_same_error(window, memory, observation, config),
        *_no_change(window, memory, observation, config),
        *_missing_worktree(memory, observation),
    ]
    return _conclude(signals, memory, config)


def _exists(observation: Observation) -> bool:
    return (
        observation.worktree is not None and bool(observation.worktree.path) and observation.worktree.exists
    )


def _repeat_limit(step: Step, config: Config) -> int:
    limit = config.read_repeat_limit if step.read_tool else config.repeat_limit
    return limit * config.waiting_multiplier if step.waiting else limit


def _identical_run(window: Sequence[Step], indexes: list[int]) -> int:
    """Count the latest occurrences of one call that gave the same result with no edit between them."""
    count = 1
    for earlier, later in zip(reversed(indexes[:-1]), reversed(indexes[1:]), strict=True):
        edited = any(step.writes for step in window[earlier + 1 : later])
        if window[earlier].result != window[later].result or edited:
            break
        count += 1
    return count


def _repeat_signal(
    window: Sequence[Step], indexes: list[int], observation: Observation, config: Config
) -> Signal | None:
    last = window[indexes[-1]]
    if last.writes or last.result is None:
        return None
    if any(step.writes for step in window[indexes[-1] + 1 :]):
        return None
    if observation.next_call is not None and observation.next_call.call != last.call:
        return None
    limit, count = _repeat_limit(last, config), _identical_run(window, indexes)
    if count < limit:
        return None
    if observation.next_call is not None:
        action = Action.BLOCK
    elif count >= limit + config.interrupt_margin and not last.waiting:
        action = Action.INTERRUPT
    else:
        action = Action.WARN
    reason = f"the same call gave the same result {count} times: {last.label}"
    return Signal(Kind.SAME_CALL, action, count, reason, call=last.call, result=last.result)


def _same_call(window: Sequence[Step], observation: Observation, config: Config) -> list[Signal]:
    groups: dict[str, list[int]] = {}
    for index, step in enumerate(window):
        groups.setdefault(step.call, []).append(index)
    found = (_repeat_signal(window, indexes, observation, config) for indexes in groups.values())
    return [signal for signal in found if signal is not None]


def _error_run(window: Sequence[Step]) -> tuple[str | None, int, str]:
    """Return the error that ends the window, how many failures in a row carry it, and the last failing label.

    Edits and reads between failures do not break the run, because the edit did not fix the cause; a step that
    succeeds, and a different error, do. Waiting steps are ignored.
    """
    error, count, label = None, 0, ""
    for step in reversed([step for step in window if not step.waiting]):
        if step.error and error in (None, step.error):
            error, count, label = step.error, count + 1, label or step.label
        elif step.error or not step.neutral:
            break
    return error, count, label


def _same_error(
    window: Sequence[Step], memory: Memory, observation: Observation, config: Config
) -> list[Signal]:
    error, count, label = _error_run(window)
    if error is None or count < config.error_limit:
        return []
    if observation.prior_cycles.get(error, 0) + 1 >= config.cycle_limit:
        action = Action.HALT
    elif count < config.error_limit + config.interrupt_margin:
        action = Action.WARN
    elif memory.interrupted_at is not None and count > memory.interrupted_at:
        action = Action.ESCALATE
    else:
        action = Action.INTERRUPT
    reason = f"the same error {count} times in a row, last after: {label}"
    return [Signal(Kind.SAME_ERROR, action, count, reason, error=error)]


def _track_change(window: Sequence[Step], memory: Memory, observation: Observation) -> ChangeMark | None:
    """Return the mark of the last worktree change; a first sighting is presumed unchanged since the oldest step."""
    fingerprint = observation.worktree.fingerprint if observation.worktree else None
    mark = memory.change
    if fingerprint is None:
        return mark
    if mark is None:
        since = (
            (memory.total_steps - len(window), window[0].at)
            if window
            else (memory.total_steps, observation.now)
        )
        return ChangeMark(fingerprint, *since)
    if mark.at > observation.now:
        # The clock was set back: counting from the future would hide a stall until the clock reaches it again.
        return replace(mark, at=observation.now)
    if fingerprint != mark.signature or mark.step_index > memory.total_steps:
        return ChangeMark(fingerprint, memory.total_steps, observation.now)
    return mark


def _no_change(
    window: Sequence[Step], memory: Memory, observation: Observation, config: Config
) -> list[Signal]:
    mark = memory.change
    queued = any(step.waiting for step in window[-RECENT_WAIT_STEPS:])
    if mark is None or observation.read_only or observation.waiting or queued:
        return []
    steps, minutes = memory.total_steps - mark.step_index, (observation.now - mark.at) / 60
    if steps < config.stall_steps and minutes < config.stall_minutes:
        return []
    doubled = steps >= 2 * config.stall_steps or minutes >= 2 * config.stall_minutes
    action = Action.INTERRUPT if doubled else Action.WARN
    return [
        Signal(
            Kind.NO_CHANGE,
            action,
            steps,
            f"the worktree did not change for {steps} steps and {minutes:.0f} min",
        )
    ]


def _missing_worktree(memory: Memory, observation: Observation) -> list[Signal]:
    worktree = observation.worktree
    if worktree is None or worktree.exists or not memory.worktree_seen:
        return []
    return [
        Signal(
            Kind.MISSING_WORKTREE,
            Action.INTERRUPT,
            1,
            f"the working directory {worktree.path} no longer exists",
        )
    ]


def _conclude(signals: list[Signal], memory: Memory, config: Config) -> Evaluation:
    errors = [signal for signal in signals if signal.kind is Kind.SAME_ERROR]
    interrupted_at = memory.interrupted_at if errors else None
    for signal in errors:
        if signal.action is Action.INTERRUPT:
            interrupted_at = signal.repetitions
    if not signals:
        return Evaluation(Verdict(), replace(memory, last_verdict=None, interrupted_at=interrupted_at))
    top = max(signals, key=lambda signal: SEVERITY.index(signal.action))
    key = (top.kind.value, top.action.value)
    guidance = config.guidance["halt" if top.action is Action.HALT else top.kind.value]
    verdict = Verdict(
        action=top.action,
        kind=top.kind,
        repetitions=top.repetitions,
        reason=top.reason,
        guidance=guidance,
        call_signature=top.call,
        result_signature=top.result,
        error_signature=top.error,
        changed=memory.last_verdict != key,
    )
    new_error = next((s.error for s in errors if s.error not in memory.counted_errors), None)
    counted = memory.counted_errors + ((new_error,) if new_error else ())
    updated = replace(memory, last_verdict=key, interrupted_at=interrupted_at, counted_errors=counted)
    return Evaluation(verdict, updated, new_error)

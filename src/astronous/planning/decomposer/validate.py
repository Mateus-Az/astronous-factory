"""Checks a whole request against the queue and returns every problem found. Pure; changes nothing."""

from collections.abc import Mapping, Sequence
from typing import Any

from astronous.planning.decomposer.graph import find_cycle
from astronous.planning.decomposer.model import QueueTask, Request
from astronous.planning.decomposer.rules import slice_errors, slice_id, slice_key
from astronous.planning.decomposer.settings import Settings

STRATEGIES = ("vertical", "expand_contract")
PHASES = ("expand", "migrate", "contract")


def validate(request: Request, queue: Sequence[QueueTask], settings: Settings) -> list[str]:
    """Return all errors; an empty list means the request can be accepted."""
    queue_by_id = {task.id: task for task in queue}
    errors = [] if request.summary.strip() else ["the request text is empty"]
    if not request.slices:
        errors.append("the request has no slices")
    keys = [slice_key(raw, index) for index, raw in enumerate(request.slices)]
    for index, raw in enumerate(request.slices):
        errors += slice_errors(raw, keys[index], settings, set(queue_by_id))
    errors += _duplicate_errors(request.slices, keys)
    errors += _strategy_errors(request, keys)
    errors += _dependency_errors(request.slices, keys, set(queue_by_id))
    errors += _parent_errors(request.parent, queue_by_id, settings)
    return errors


def _duplicate_errors(slices: Sequence[Mapping[str, Any]], keys: list[str]) -> list[str]:
    errors, seen_keys, seen_ids = [], set(), set()
    for key, raw in zip(keys, slices, strict=True):
        task_id = slice_id(raw, key)
        if key in seen_keys:
            errors.append(f"slice key {key} is used twice")
        if task_id in seen_ids:
            errors.append(f"task id {task_id} is used twice")
        seen_keys.add(key)
        seen_ids.add(task_id)
    return errors


def _after(raw: Mapping[str, Any]) -> list[str]:
    after = raw.get("after")
    return [str(entry) for entry in after] if isinstance(after, list) else []


def _dependency_errors(
    slices: Sequence[Mapping[str, Any]], keys: list[str], queue_ids: set[str]
) -> list[str]:
    errors: list[str] = []
    graph: dict[str, list[str]] = {}
    known = set(keys)
    for key, raw in zip(keys, slices, strict=True):
        graph[key] = []
        for target in _after(raw):
            if target == key:
                errors.append(f"{key}: depends on itself")
            elif target in known:
                graph[key].append(target)
            elif target not in queue_ids:
                errors.append(
                    f"{key}: after names {target}, which is neither a slice of this request nor a queued task"
                )
    cycle = find_cycle(graph)
    if cycle:
        errors.append(f"dependency cycle: {' -> '.join(cycle)}")
    return errors


def _strategy_errors(request: Request, keys: list[str]) -> list[str]:
    if request.strategy not in STRATEGIES:
        return [f"unknown strategy {request.strategy!r}; use one of {', '.join(STRATEGIES)}"]
    if request.strategy == "vertical":
        misplaced = any("phase" in raw for raw in request.slices)
        return ["phase only applies to the expand_contract strategy"] if misplaced else []
    return _three_step_errors(request.slices, keys)


def _three_step_errors(slices: Sequence[Mapping[str, Any]], keys: list[str]) -> list[str]:
    errors = [
        f"{key}: in expand_contract the phase must be one of {', '.join(PHASES)}"
        for key, raw in zip(keys, slices, strict=True)
        if raw.get("phase") not in PHASES
    ]
    by_phase = {
        phase: [k for k, raw in zip(keys, slices, strict=True) if raw.get("phase") == phase]
        for phase in PHASES
    }
    if len(by_phase["expand"]) != 1 or not by_phase["migrate"] or len(by_phase["contract"]) != 1:
        return [
            *errors,
            "expand_contract needs one expand slice, at least one migrate slice and one contract slice",
        ]
    after = {key: _after(raw) for key, raw in zip(keys, slices, strict=True)}
    expand, contract = by_phase["expand"][0], by_phase["contract"][0]
    for key in by_phase["migrate"]:
        if expand not in after[key]:
            errors.append(f"{key}: a migrate slice must depend on the expansion {expand}")
        if key not in after[contract]:
            errors.append(f"{contract}: the contraction must depend on every migration; {key} is missing")
    return errors


def _parent_errors(parent: str | None, queue_by_id: Mapping[str, QueueTask], settings: Settings) -> list[str]:
    if parent is None:
        return []
    task = queue_by_id.get(parent)
    if task is None:
        return [f"parent {parent} is not in the queue"]
    if task.state in settings.locked_states:
        return [f"parent {parent} is already under way or finished (state {task.state}); do not split it"]
    return []

"""Decides: a request and the queue in, a `Decision` out. Time is passed in; nothing is read or written here."""

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.planning.decomposer.areas import AreaIndex
from astronous.planning.decomposer.graph import stable_order
from astronous.planning.decomposer.model import ACCEPTED, REFUSED, SPLIT, Decision, QueueTask, Request, Task
from astronous.planning.decomposer.rules import slice_id, slice_key
from astronous.planning.decomposer.settings import Settings
from astronous.planning.decomposer.validate import validate

CRITERIA_HEADING = "Acceptance criteria:"
DEPENDENCY_HEADING = "Depends on:"


def decompose(request: Request, queue: Sequence[QueueTask], settings: Settings, now: float) -> Decision:
    """Validate the whole request, then order its slices so blockers come first.

    Either every slice is accepted or none is: a refusal lists all errors and carries no tasks.
    """
    errors = validate(request, queue, settings)
    keys = [slice_key(raw, index) for index, raw in enumerate(request.slices)]
    ids = {key: slice_id(raw, key) for key, raw in zip(keys, request.slices, strict=True)}
    moment = time.gmtime(now)
    decision_id = f"{time.strftime('%Y%m%d-%H%M%S', moment)}-{next(iter(ids.values()), 'empty')}"
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", moment)
    if errors:
        return Decision(
            id=decision_id,
            created_at=created_at,
            summary=request.summary,
            outcome=REFUSED,
            reason=f"{len(errors)} error(s); nothing was saved",
            parent=request.parent,
            errors=tuple(errors),
        )
    tasks, warnings = _build_tasks(request, keys, ids, queue, settings)
    minutes = sum(task.estimate_minutes for task in tasks)
    return Decision(
        id=decision_id,
        created_at=created_at,
        summary=request.summary,
        outcome=ACCEPTED if len(tasks) == 1 else SPLIT,
        reason=f"{len(tasks)} slice(s), {minutes} minutes in total",
        parent=request.parent,
        order=tuple(task.id for task in tasks),
        tasks=tuple(tasks),
        warnings=tuple(warnings),
    )


@dataclass(frozen=True)
class _Context:
    ids: Mapping[str, str]
    parent: str | None
    running: AreaIndex
    items: Mapping[str, list[str]]
    settings: Settings


def _build_tasks(
    request: Request, keys: list[str], ids: Mapping[str, str], queue: Sequence[QueueTask], settings: Settings
) -> tuple[list[Task], list[str]]:
    raw_by_key = dict(zip(keys, request.slices, strict=True))
    graph = {key: [d for d in _after(raw) if d in raw_by_key] for key, raw in raw_by_key.items()}
    running = AreaIndex((task.id, task.areas) for task in queue if task.state in settings.active_states)
    context = _Context(ids, request.parent, running, _owners_of_items(queue), settings)
    tasks, warnings = [], []
    for key in stable_order(graph):
        task = _build_task(key, raw_by_key[key], context)
        tasks.append(task)
        warnings += _duplicate_warnings(task, context.items)
    return tasks, warnings


def _after(raw: Mapping[str, Any]) -> list[str]:
    return list(raw.get("after") or [])


def _build_task(key: str, raw: Mapping[str, Any], context: _Context) -> Task:
    after = tuple(context.ids.get(target, target) for target in _after(raw))
    areas = tuple(raw["areas"])
    return Task(
        id=context.ids[key],
        title=raw["title"],
        text=_final_text(raw["text"], raw["criteria"], after, context.settings),
        areas=areas,
        criteria=tuple(raw["criteria"]),
        estimate_minutes=raw["estimate_minutes"],
        risk=raw["risk"],
        surfaces=tuple(raw["surfaces"]),
        after=after,
        items=tuple(raw.get("items") or ()),
        phase=raw.get("phase"),
        parent=context.parent,
        continues_from=raw.get("continues_from"),
        waits_for=tuple(sorted(context.running.overlapping(areas))),
    )


def _final_text(text: str, criteria: Sequence[str], after: Sequence[str], settings: Settings) -> str:
    """Keep one dependency line, in the final ids, and make the criteria part of the text the agent reads."""
    text = settings.dependency_line.sub("", text).rstrip()
    if CRITERIA_HEADING not in text:
        text += f"\n\n{CRITERIA_HEADING}\n" + "\n".join(f"- {criterion}" for criterion in criteria)
    if after:
        text += f"\n\n{DEPENDENCY_HEADING} {', '.join(after)}"
    return text


def _owners_of_items(queue: Sequence[QueueTask]) -> dict[str, list[str]]:
    owners: dict[str, list[str]] = {}
    for task in queue:
        for item in task.items:
            owners.setdefault(item, []).append(task.id)
    return owners


def _duplicate_warnings(task: Task, owners: Mapping[str, list[str]]) -> list[str]:
    shared = sorted({owner for item in task.items for owner in owners.get(item, ())})
    return [f"{task.id}: items already appear in {shared}; possible duplicate"] if shared else []

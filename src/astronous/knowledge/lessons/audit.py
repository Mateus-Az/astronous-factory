"""Looks at the whole set and says what needs a person: promote, triage, rewrite, retire. Pure; changes nothing."""

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from astronous.knowledge.lessons.model import LEVELS, STATES, Lesson
from astronous.knowledge.lessons.settings import AuditSettings

DAY = 86_400
_GLOB = re.compile(r"[*?\[]")


@dataclass(frozen=True)
class Effect:
    """How often a lesson was handed to a job, how often the same failure came back, how often the job passed."""

    injected: int
    repeated: int
    successes: int


@dataclass(frozen=True)
class AuditReport:
    promote: tuple[str, ...]
    pending: tuple[str, ...]
    obsolete: tuple[str, ...]
    stalled: tuple[str, ...]
    ineffective: tuple[str, ...]
    integrity: tuple[str, ...]
    triage: bool
    summary: Mapping[str, int]
    effectiveness: Mapping[str, Effect]


def audit(
    lessons: Sequence[Lesson],
    events: Sequence[Mapping[str, Any]],
    settings: AuditSettings,
    now: float,
    path_exists: Callable[[str], bool] | None = None,
) -> AuditReport:
    """Build the report. `path_exists` is given only when a repository is available to check file paths."""
    active = [lesson for lesson in lessons if lesson.state == "active"]
    proposals = [lesson for lesson in lessons if lesson.state == "proposal"]
    effects = effectiveness(lessons, events)
    return AuditReport(
        promote=_ids(_promotable(active)),
        pending=_ids(_pending(lessons)),
        obsolete=_ids(_obsolete(active, settings, now, path_exists)),
        stalled=_ids(_stalled(proposals, settings, now)),
        ineffective=_ineffective(active, effects, settings),
        integrity=_integrity(lessons),
        triage=len(proposals) > settings.triage_above,
        summary={
            "active": len(active),
            "proposals": len(proposals),
            "promoted": sum(lesson.state == "promoted" for lesson in lessons),
            "triaged": sum(lesson.automatic and lesson.state in ("active", "promoted") for lesson in lessons),
        },
        effectiveness=effects,
    )


def effectiveness(lessons: Sequence[Lesson], events: Sequence[Mapping[str, Any]]) -> dict[str, Effect]:
    """Count, per lesson, the jobs that received it while it was active and how those jobs ended.

    A job with no recorded outcome counts as injected only: it proves nothing yet.
    """
    applied = {lesson.id: lesson.applied_at for lesson in lessons}
    outcomes = {event["job_id"]: event for event in events if event["type"] == "outcome"}
    seen: set[tuple[str, str]] = set()
    totals: dict[str, list[int]] = {}
    for event in events:
        pair = (event.get("lesson_id", ""), event.get("job_id", ""))
        if event["type"] != "injected" or pair in seen or not _was_active(applied, event):
            continue
        seen.add(pair)
        counts = totals.setdefault(pair[0], [0, 0, 0])
        counts[0] += 1
        outcome = outcomes.get(pair[1])
        if outcome is not None:
            repeated = not outcome["passed"] and pair[0] in outcome.get("repeated", ())
            counts[1] += repeated
            counts[2] += bool(outcome["passed"])
    return {lesson_id: Effect(*counts) for lesson_id, counts in sorted(totals.items())}


def _was_active(applied: Mapping[str, float | None], event: Mapping[str, Any]) -> bool:
    since = applied.get(event.get("lesson_id", ""))
    return since is not None and since <= event["at"]


def _cost_order(lesson: Lesson) -> tuple[float, int, str]:
    return (-lesson.total_minutes, -lesson.occurrences, lesson.id)


def _ids(lessons: Sequence[Lesson]) -> tuple[str, ...]:
    return tuple(lesson.id for lesson in sorted(lessons, key=_cost_order))


def _promotable(active: Sequence[Lesson]) -> list[Lesson]:
    """A warning that failed again after it was active did not work: it should become a check or a structure."""
    return [
        lesson
        for lesson in active
        if lesson.level == "warning"
        and lesson.applied_at is not None
        and any(item.occurred_at > lesson.applied_at for item in lesson.evidence)
    ]


def _pending(lessons: Sequence[Lesson]) -> list[Lesson]:
    """Repeated warnings nobody has put into force yet; never counted as a warning that failed."""
    return [
        lesson
        for lesson in lessons
        if lesson.level == "warning"
        and lesson.occurrences >= 2
        and (
            lesson.state in ("proposal", "ignored")
            or (lesson.state == "active" and lesson.applied_at is None)
        )
    ]


def _obsolete(
    active: Sequence[Lesson], settings: AuditSettings, now: float, path_exists: Callable[[str], bool] | None
) -> list[Lesson]:
    limit = settings.obsolete_after_days * DAY
    return [
        lesson
        for lesson in active
        if (now - lesson.updated_at > limit and lesson.occurrences == 1)
        or (path_exists is not None and _has_missing_path(lesson, path_exists))
    ]


def _has_missing_path(lesson: Lesson, path_exists: Callable[[str], bool]) -> bool:
    return any(not _GLOB.search(path) and not path_exists(path) for path in lesson.files)


def _stalled(proposals: Sequence[Lesson], settings: AuditSettings, now: float) -> list[Lesson]:
    return [item for item in proposals if now - item.created_at > settings.stalled_after_days * DAY]


def _integrity(lessons: Sequence[Lesson]) -> tuple[str, ...]:
    counts = Counter(lesson.id for lesson in lessons)
    problems = {f"{lesson_id}: repeated id" for lesson_id, count in counts.items() if count > 1}
    for lesson in lessons:
        if lesson.level not in LEVELS or lesson.state not in STATES:
            problems.add(f"{lesson.id}: unknown level or state")
        if lesson.state == "replaced" and lesson.replaced_by not in counts:
            problems.add(f"{lesson.id}: replaced by an id that does not exist")
        if lesson.state != "replaced" and lesson.replaced_by:
            problems.add(f"{lesson.id}: names a replacement but is not replaced")
    return tuple(sorted(problems))


def _ineffective(
    active: Sequence[Lesson], effects: Mapping[str, Effect], settings: AuditSettings
) -> tuple[str, ...]:
    """The active lessons whose failures keep coming back; a retired or promoted one is judged no more."""
    return tuple(
        sorted(
            lesson.id
            for lesson in active
            if lesson.id in effects and effects[lesson.id].repeated >= settings.ineffective_after
        )
    )

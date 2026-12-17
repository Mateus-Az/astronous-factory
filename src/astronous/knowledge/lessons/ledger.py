"""The rules that change the set of lessons: add evidence, replace, mark. Pure: lessons in, lessons out."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from astronous.knowledge.lessons.intake import Submission
from astronous.knowledge.lessons.model import (
    LIVE_STATES,
    MARKABLE_STATES,
    Evidence,
    Lesson,
    LessonError,
)
from astronous.knowledge.lessons.text import slugify, words

_AUTOMATIC_SCOPE_LIMIT = 8


@dataclass(frozen=True)
class Update:
    """The lessons after a change, what happened (`created`, `updated` or `unchanged`) and the journal lines."""

    lessons: tuple[Lesson, ...]
    outcome: str
    lesson_id: str
    journal: tuple[dict[str, Any], ...] = ()


def record(lessons: Sequence[Lesson], submission: Submission, now: float) -> Update:
    """Add a lesson, or add this occurrence to the one it repeats.

    The same `source_id` twice changes nothing, so a retry after a crash never counts a failure twice.

    Raises:
        LessonError: The id belongs to a replaced lesson.
    """
    existing = _find_repeated(lessons, submission)
    if existing is None:
        return _create(lessons, submission, now)
    if any(item.source_id == submission.source_id for item in existing.evidence):
        return Update(tuple(lessons), "unchanged", existing.id)
    return _add_evidence(lessons, existing, submission, now)


def replace_lesson(lessons: Sequence[Lesson], old_id: str, submission: Submission, now: float) -> Update:
    """Create the new lesson and retire the old one, so the two never sit side by side.

    Raises:
        LessonError: The old lesson is unknown or already replaced, or the new one is the old one.
    """
    old = _get(lessons, old_id)
    if old.state == "replaced":
        raise LessonError(f"lesson {old_id} was already replaced by {old.replaced_by}; replace that one")
    if submission.id and any(item.id == submission.id for item in lessons):
        raise LessonError(f"lesson id {submission.id} already exists; choose another id for the new lesson")
    created = record(lessons, submission, now)
    if created.lesson_id == old_id:
        raise LessonError("the new lesson repeats the old one; edit it in place by registering the same id")
    retired = replace(old, state="replaced", replaced_by=created.lesson_id, replaced_at=now, updated_at=now)
    entry = {"at": now, "action": "replaced", "id": old_id, "by": created.lesson_id}
    return Update(
        _swap(created.lessons, retired), created.outcome, created.lesson_id, (*created.journal, entry)
    )


def mark(
    lessons: Sequence[Lesson], lesson_id: str, state: str, now: float, ref: str | None, note: str | None
) -> Update:
    """Move a lesson through its life: active, promoted, archived or ignored.

    Raises:
        LessonError: The lesson is unknown, replaced, or the state is not one a person can set.
    """
    if state not in MARKABLE_STATES:
        raise LessonError(f"state must be one of {', '.join(MARKABLE_STATES)}")
    lesson = _get(lessons, lesson_id)
    if lesson.state == "replaced":
        raise LessonError(f"lesson {lesson_id} was replaced by {lesson.replaced_by}; mark that one")
    applied_at = now if state == "active" and lesson.applied_at is None else lesson.applied_at
    changed = replace(
        lesson,
        state=state,
        updated_at=now,
        applied_at=applied_at,
        ref=ref or lesson.ref,
        note=note or lesson.note,
    )
    entry = {"at": now, "action": "marked", "id": lesson_id, "state": state}
    return Update(_swap(lessons, changed), "updated", lesson_id, (entry,))


def _scope(level: str, files: Sequence[str], topics: Sequence[str], project: str) -> tuple[Any, ...]:
    return (level, tuple(sorted(files)), tuple(sorted(topics)), project)


def _find_repeated(lessons: Sequence[Lesson], submission: Submission) -> Lesson | None:
    if submission.id:
        same_id = next((lesson for lesson in lessons if lesson.id == submission.id), None)
        if same_id and same_id.state == "replaced":
            raise LessonError(f"lesson id {submission.id} was replaced; register the rule under a new id")
        return same_id
    scope = _scope(submission.level, submission.files, submission.topics, submission.project)
    rule_words = words(submission.rule)
    for lesson in lessons:
        if (
            lesson.state in LIVE_STATES
            and _scope(lesson.level, lesson.files, lesson.topics, lesson.project) == scope
            and words(lesson.rule) == rule_words
        ):
            return lesson
    return None


def _evidence(submission: Submission, now: float) -> Evidence:
    occurred = submission.occurred_at if submission.occurred_at is not None else now
    return Evidence(submission.source_id, occurred, submission.minutes, submission.symptom[:200])


def _create(lessons: Sequence[Lesson], submission: Submission, now: float) -> Update:
    identifier = submission.id or slugify(submission.title or submission.rule, {item.id for item in lessons})
    lesson = Lesson(
        id=identifier,
        title=submission.title or submission.rule[:80],
        symptom=submission.symptom,
        rule=submission.rule,
        level=submission.level,
        files=submission.files,
        topics=submission.topics,
        environments=submission.environments,
        state=submission.state,
        automatic=submission.automatic,
        created_at=now,
        updated_at=now,
        applied_at=now if submission.state == "active" else None,
        occurrences=1,
        total_minutes=submission.minutes,
        evidence=(_evidence(submission, now),),
        check_target=submission.check_target,
        project=submission.project,
    )
    entry = {"at": now, "action": "created", "id": identifier, "source_id": submission.source_id}
    return Update((*lessons, lesson), "created", identifier, (entry,))


def _add_evidence(lessons: Sequence[Lesson], existing: Lesson, submission: Submission, now: float) -> Update:
    files, topics = existing.files, existing.topics
    if existing.automatic:
        files = tuple(sorted({*files, *submission.files}))[:_AUTOMATIC_SCOPE_LIMIT]
        topics = tuple(sorted({*topics, *submission.topics}))[:_AUTOMATIC_SCOPE_LIMIT]
    grown = replace(
        existing,
        files=files,
        topics=topics,
        evidence=(*existing.evidence, _evidence(submission, now)),
        occurrences=existing.occurrences + 1,
        total_minutes=existing.total_minutes + submission.minutes,
        updated_at=now,
    )
    entry = {"at": now, "action": "evidence", "id": existing.id, "source_id": submission.source_id}
    return Update(_swap(lessons, grown), "updated", existing.id, (entry,))


def _get(lessons: Sequence[Lesson], lesson_id: str) -> Lesson:
    for lesson in lessons:
        if lesson.id == lesson_id:
            return lesson
    raise LessonError(f"no lesson with id {lesson_id}; see `lessons list`")


def _swap(lessons: Sequence[Lesson], changed: Lesson) -> tuple[Lesson, ...]:
    return tuple(changed if lesson.id == changed.id else lesson for lesson in lessons)

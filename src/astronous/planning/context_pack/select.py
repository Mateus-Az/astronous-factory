"""Chooses what applies to one task: valid messages, relevant lessons, neighbors that overlap. Pure."""

import fnmatch
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from astronous.planning.context_pack.model import Lesson, Message, Neighbor, Task
from astronous.planning.context_pack.text import fold

BROADCAST = "all"
URGENT = "urgent"
_CLOSED_MESSAGE_STATES = frozenset({"cancelled", "expired", "acknowledged"})
_ENVIRONMENT_BONUS = 3
_FILE_BONUS = 4
_TOPIC_BONUS = 2


@dataclass(frozen=True)
class RelatedNeighbor:
    id: str
    shared_areas: tuple[str, ...]
    shared_files: tuple[str, ...]
    requests: str


def paths_overlap(first: str, second: str) -> bool:
    """True when two paths are equal or one is a directory that contains the other."""
    a = first.replace("\\", "/").removeprefix("./").rstrip("/")
    b = second.replace("\\", "/").removeprefix("./").rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def active_messages(messages: Iterable[Message], task_id: str, now: float) -> tuple[Message, ...]:
    """Messages for this task (or everyone) that are open, due and not expired; urgent first."""
    valid = [
        message
        for message in messages
        if message.recipient in (task_id, BROADCAST)
        and message.state not in _CLOSED_MESSAGE_STATES
        and (message.deadline is None or message.deadline >= now)
        and (message.deliver_after or 0) <= now
    ]
    return tuple(sorted(valid, key=lambda m: (m.priority != URGENT, m.created_at, m.id)))


def applicable_lessons(
    lessons: Iterable[Lesson], task: Task, files: Sequence[str], environment: str | None
) -> tuple[Lesson, ...]:
    """Active lessons that match the task's files or topics and its environment; best match first."""
    candidates = (*task.areas, *files)
    words = fold(f"{task.title} {task.text} {' '.join(task.areas)}")
    scored = []
    for lesson in lessons:
        if lesson.state != "active" or (
            lesson.environments
            and environment
            and fold(environment) not in {fold(name) for name in lesson.environments}
        ):
            continue
        by_file = any(_matches(candidate, pattern) for pattern in lesson.files for candidate in candidates)
        by_topic = any(folded and folded in words for folded in map(fold, lesson.topics))
        if by_file or by_topic:
            score = (
                _FILE_BONUS * by_file
                + _TOPIC_BONUS * by_topic
                + _ENVIRONMENT_BONUS * bool(lesson.environments and environment)
            )
            scored.append((-score, lesson.id, lesson))
    return tuple(lesson for *_, lesson in sorted(scored, key=lambda item: item[:2]))


def related_neighbors(
    neighbors: Iterable[Neighbor], task: Task, own_files: Sequence[str]
) -> tuple[RelatedNeighbor, ...]:
    """Neighbors whose areas overlap ours, or that changed a file we changed or own."""
    own = set(own_files)
    related = []
    for neighbor in sorted(neighbors, key=lambda n: n.id):
        shared_areas = sorted(
            {
                x
                for x in (*neighbor.areas, *task.areas)
                if _overlaps_any(x, neighbor.areas) and _overlaps_any(x, task.areas)
            }
        )
        shared_files = sorted(f for f in neighbor.touched if f in own or _overlaps_any(f, task.areas))
        if shared_areas or shared_files:
            related.append(
                RelatedNeighbor(
                    neighbor.id, tuple(shared_areas), tuple(shared_files), neighbor.requests.strip()
                )
            )
    return tuple(related)


def _overlaps_any(path: str, others: Iterable[str]) -> bool:
    return any(paths_overlap(path, other) for other in others)


def _matches(candidate: str, pattern: str) -> bool:
    """Compare a file or an area with the scope of a lesson; either side may be a pattern or a folder."""
    left = candidate.replace("\\", "/").removeprefix("./")
    right = pattern.replace("\\", "/").removeprefix("./")
    return (
        fnmatch.fnmatch(left, right)
        or fnmatch.fnmatch(right, left)
        or paths_overlap(left.rstrip("/*"), right.rstrip("/*"))
    )

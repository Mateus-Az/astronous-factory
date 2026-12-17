"""The lessons a person confirmed, kept in the database so that an order finds the ones that fit without reading a file."""

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from typing import Any

from astronous.coordinator.rows import dump
from astronous.coordinator.store import Change
from astronous.knowledge.lessons.model import Lesson
from astronous.knowledge.lessons.search import Query, search
from astronous.knowledge.lessons.settings import SearchSettings, Weights

_KEY = "lessons"


def store_confirmed(change: Change, lessons: Iterable[Lesson], options: SearchSettings) -> None:
    """Replace what is in force. The evidence stays in the file: it can be long, and only the audit reads it."""
    confirmed = [{**asdict(lesson), "evidence": []} for lesson in lessons if lesson.state == "active"]
    value = dump({"search": asdict(options), "lessons": confirmed})
    change.connection.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (_KEY, value))


def find_lessons(
    connection: sqlite3.Connection,
    files: Sequence[str],
    names: Sequence[str] = (),
    environment: str | None = None,
    *,
    project: str,
    restricted: bool,
) -> list[dict[str, Any]]:
    """Return the confirmed lessons of `project` about these files, profile or role names, or machine, best first.

    A lesson of no project is only for a project that does not restrict its accounts.
    """
    row = connection.execute("SELECT value FROM meta WHERE key = ?", (_KEY,)).fetchone()
    stored = json.loads(row["value"]) if row else {"lessons": []}
    if not stored["lessons"] or not (files or names or environment):
        return []
    options = stored["search"]
    query = Query(
        tuple(files),
        (),
        environment,
        options["limit"],
        options["max_chars"],
        names=tuple(names),
        project=project,
        restricted=restricted,
    )
    lessons = [Lesson.from_dict(item) for item in stored["lessons"]]
    hits = search(lessons, query, Weights(**options["weights"])).hits
    return [{"id": hit.id, "level": hit.level, "rule": hit.rule, "files": list(hit.files)} for hit in hits]

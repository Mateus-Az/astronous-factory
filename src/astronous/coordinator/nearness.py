"""Tells agents what reaches them besides their request: who else changes the same files, and the notes of people.

Files are compared by name only, never by content.

An agent that runs hears it as a message; one that starts later reads the same line in its prompt. Whether two
delivered changes really collide is the question of `quality.collision`.
"""

import json
import sqlite3
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from astronous.coordinator.errors import RefusalError, invalid, not_found
from astronous.coordinator.rows import REQUEST, SubjectRow, dump, select_subjects
from astronous.coordinator.store import Change
from astronous.engine.actions import ActionKind
from astronous.engine.flow import Flow
from astronous.knowledge.lessons.extract import find_paths
from astronous.quality.roles.scope import outside

_MOST_FILES = 5
_MOST_REQUESTS = 5
NOTE = "note"
"""Rule and action under which the note of a person is journaled. The engine did not decide it."""
MAX_NOTE = 2000
MAX_NOTES = 20
"""Every later prompt of a request repeats its notes, so they are bounded."""
_EVERYWHERE = frozenset({"", ".", "*", "**", "**/*"})
"""Areas that do not say where the work is. Matching them would tell every agent about everything."""


def places_of(subject: SubjectRow) -> list[str]:
    """Return where a request works: its areas, the files its text names and those it already changed."""
    named = find_paths(f"{subject.state.get('title', '')}\n{subject.plan.get('text', '')}")
    return list(dict.fromkeys([*subject.state["areas"], *named, *subject.record.get("files", ())]))


def find_near(connection: sqlite3.Connection, subject: SubjectRow, flow: Flow) -> list[str]:
    """Return a line for each other open request that already changed files where this one works."""
    places = places_of(subject)
    definition = flow.subjects[REQUEST]
    # Without the queue, which may hold thousands that changed nothing yet.
    stages = [
        name for name, stage in definition.stages.items() if name != definition.initial and not stage.landed
    ]
    query = (
        "SELECT id, json_extract(record, '$.files') AS files FROM subjects WHERE project = ? AND kind = ? "
        f"AND ended = 0 AND stage IN ({', '.join('?' * len(stages))}) AND commit_id <> '' ORDER BY id"
    )
    rows = connection.execute(query, (subject.project, REQUEST, *stages))
    near = [(row["id"], common_files(json.loads(row["files"] or "[]"), places)) for row in rows]
    return [_describe_request(name, files) for name, files in near if files and name != subject.id][
        :_MOST_REQUESTS
    ]


def tell_about_delivery(change: Change, subject: str, files: Sequence[str]) -> None:
    """Tell the builders at work in the files that a request just delivered."""
    row = select_subjects(change.connection, [subject])[subject]
    for job, near in _builders_near(change.connection, row.project, files):
        if job["subject"] != subject:
            leave_message(change, job["key"], _describe_request(subject, near))


def tell_about_base(change: Change, project: str, commit: str, files: Sequence[str]) -> None:
    """Tell the builders that started from an older base that it changed files where they work."""
    for job, near in _builders_near(change.connection, project, files):
        if job["base"] != commit:
            text = (
                f"The base moved to {commit[:12]} and that changed {_name(near)}, where you work. "
                "Your folder still has the old version: do not undo the change, and keep yours small there."
            )
            leave_message(change, job["key"], text)


def leave_message(change: Change, job: str, text: str) -> bool:
    """Leave a message for a job, unless it already has the same one."""
    query = (
        "INSERT INTO messages (job_key, text, priority, sent_at) SELECT :job, :text, 'normal', :now "
        "WHERE NOT EXISTS (SELECT 1 FROM messages WHERE job_key = :job AND text = :text)"
    )
    return change.connection.execute(query, {"job": job, "text": text, "now": change.now}).rowcount > 0


def leave_note(change: Change, request: str, text: str, by: str) -> str:
    """Keep a person's note with a request and tell the agents already ordered for it; return its stage.

    The same note by the same person is kept once, so that sending it again after a lost answer is safe.

    Raises:
        RefusalError: The note is empty or too long, or the request does not exist, has ended or is full of notes.
    """
    text, by = text.strip(), by.strip()
    if not text or not by or len(text) > MAX_NOTE:
        raise invalid(f"a note needs an author and a text of at most {MAX_NOTE} characters")
    key = f"{REQUEST}/{request}"
    found = change.connection.execute("SELECT stage, ended FROM subjects WHERE id = ?", (key,)).fetchone()
    if not found:
        raise not_found(f"request {request}")
    if found["ended"]:
        raise RefusalError(409, "ended", f"{request} already ended in {found['stage']}")
    record = select_subjects(change.connection, [key])[key].record
    notes = list(record.get("notes", ()))
    if any((note["by"], note["text"]) == (by, text) for note in notes):
        return str(found["stage"])
    if len(notes) >= MAX_NOTES:
        raise RefusalError(409, "too_many_notes", f"{request} already has {MAX_NOTES} notes")
    notes.append({"at": change.now, "by": by, "text": text})
    # The version stays: no decision reads a note, so none has to be taken again.
    change.connection.execute(
        "UPDATE subjects SET record = ? WHERE id = ?", (dump({**record, "notes": notes}), key)
    )
    _tell_ordered(change, key, notes)
    _journal_note(change, key, by, text)
    return str(found["stage"])


def describe_note(note: Mapping[str, str]) -> str:
    """Return a note as an agent reads it."""
    return f"{note['by']}: {note['text']}"


def _tell_ordered(change: Change, subject: str, notes: list[dict[str, Any]]) -> None:
    """A job nobody took yet gets the note in its prompt; one that runs gets a message."""
    jobs = change.connection.execute(
        "SELECT key, status FROM jobs WHERE subject = ? AND kind = ? AND status IN ('queued', 'leased')",
        (subject, str(ActionKind.START_AGENT)),
    ).fetchall()
    for job in jobs:
        if job["status"] == "leased":
            leave_message(
                change, job["key"], f"A note from a person, not an agent. {describe_note(notes[-1])}"
            )
        else:
            change.connection.execute(
                "UPDATE jobs SET spec = json_set(spec, '$.input.notes', json(?)) WHERE key = ?",
                (dump([describe_note(note) for note in notes]), job["key"]),
            )


def _journal_note(change: Change, subject: str, by: str, text: str) -> None:
    """Record the note among the decisions, where `why` and the events read it."""
    query = "INSERT INTO journal (at, mode) VALUES (?, ?)"
    number = change.connection.execute(query, (change.now, NOTE)).lastrowid
    change.connection.execute(
        "INSERT INTO decisions VALUES (?, ?, ?, ?, ?, ?, ?)",
        (subject, number, f"{subject}/{NOTE}", NOTE, f"{by} left a note", "done", dump([f"note = {text!r}"])),
    )


def common_files(changed: Collection[str], places: Sequence[str]) -> list[str]:
    """Return the changed files that lie in `places`, which are files, folders or patterns."""
    known = tuple(place for place in places if place not in _EVERYWHERE)
    if not known:
        return []
    elsewhere = set(outside(changed, known))
    return [name for name in changed if name not in elsewhere]


def _builders_near(
    connection: sqlite3.Connection, project: str, files: Sequence[str]
) -> list[tuple[sqlite3.Row, list[str]]]:
    """Return the builders of a project at work, each with those of `files` that lie where it works."""
    jobs = connection.execute(
        "SELECT key, subject, json_extract(spec, '$.workspace.expected_base') AS base FROM jobs "
        "WHERE status = 'leased' AND kind = ? AND project = ? AND json_extract(spec, '$.access') = 'write' "
        "ORDER BY key",
        (str(ActionKind.START_AGENT), project),
    ).fetchall()
    subjects = select_subjects(connection, [job["subject"] for job in jobs])
    near = [(job, common_files(files, places_of(subjects[job["subject"]]))) for job in jobs]
    return [(job, found) for job, found in near if found]


def _describe_request(name: str, files: Sequence[str]) -> str:
    return (
        f"{name} also changed {_name(files)} and is not on the base yet. "
        "Keep your change small there, so that both fit together."
    )


def _name(files: Sequence[str]) -> str:
    """Name a few files. The names come from a repository, so one that could start a line of its own is only counted."""
    named = [name for name in files if name.isprintable()][:_MOST_FILES]
    more = len(files) - len(named)
    return ", ".join(named) + (f" and {more} more" if more else "")

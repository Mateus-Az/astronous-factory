"""The lessons use cases: each one reads the store, applies a pure rule and writes the result.

Time is passed in. Reading the factory's own artifacts is not here; failure records arrive as files.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from astronous.knowledge.lessons import extract as extraction
from astronous.knowledge.lessons import ledger
from astronous.knowledge.lessons.audit import AuditReport, audit
from astronous.knowledge.lessons.intake import parse_submission
from astronous.knowledge.lessons.ledger import Update
from astronous.knowledge.lessons.model import Lesson, LessonError
from astronous.knowledge.lessons.search import Query, SearchResult, search
from astronous.knowledge.lessons.settings import Settings
from astronous.knowledge.lessons.store import Store, Transaction


@dataclass(frozen=True)
class ExtractReport:
    created: int
    updated: int
    unchanged: int
    ignored: int
    skipped_lines: int
    missing_sources: tuple[str, ...]


def register(store: Store, raw: Mapping[str, Any], settings: Settings, now: float) -> Update:
    """Add a lesson or an occurrence of one. A refused lesson leaves the store untouched."""
    submission = parse_submission(raw, settings.max_rule_chars)
    with store.transaction() as transaction:
        return transaction.apply(ledger.record(transaction.lessons, submission, now))


def propose(store: Store, raws: Sequence[Mapping[str, Any]], settings: Settings, now: float) -> list[str]:
    """Store what went wrong as proposals; return the id of the lesson each one is about, or empty for none.

    A proposal that repeats a lesson counts as one more occurrence of it. One that is refused, or is new while
    `max_proposals` wait for a person, is left out.
    """
    found = []
    with store.transaction() as transaction:
        waiting = sum(lesson.state == "proposal" for lesson in transaction.lessons)
        for raw in raws:
            try:
                submission = parse_submission({**raw, "state": "proposal"}, settings.max_rule_chars)
                update = ledger.record(transaction.lessons, submission, now)
            except LessonError:
                found.append("")
                continue
            is_new = update.outcome == "created"
            if is_new and waiting >= settings.max_proposals:
                found.append("")
                continue
            waiting += is_new
            found.append(transaction.apply(update).lesson_id)
    return found


def replace(store: Store, old_id: str, raw: Mapping[str, Any], settings: Settings, now: float) -> Update:
    """Create a lesson and retire the one it replaces."""
    submission = parse_submission(raw, settings.max_rule_chars)
    with store.transaction() as transaction:
        return transaction.apply(ledger.replace_lesson(transaction.lessons, old_id, submission, now))


def mark(store: Store, lesson_id: str, state: str, now: float, ref: str | None, note: str | None) -> Update:
    with store.transaction() as transaction:
        return transaction.apply(ledger.mark(transaction.lessons, lesson_id, state, now, ref, note))


def find(
    store: Store, query: Query, settings: Settings, now: float, job_id: str | None = None
) -> SearchResult:
    """Search; with `job_id`, remember which lessons that job received, so `audit` can tell if they worked."""
    result = search(store.lessons(), query, settings.search.weights)
    if job_id:
        note_given(store, [hit.id for hit in result.hits], job_id, now)
    return result


def note_given(store: Store, lesson_ids: Sequence[str], job_id: str, now: float) -> None:
    """Remember which lessons a job received, whoever chose them."""
    store.add_events(
        [{"type": "injected", "lesson_id": item, "job_id": job_id, "at": now} for item in lesson_ids]
    )


def record_outcome(store: Store, job_id: str, passed: bool, repeated: Sequence[str], now: float) -> None:
    """Tell how a job ended and which lessons' failures came back in it."""
    store.add_events(
        [{"type": "outcome", "job_id": job_id, "passed": passed, "repeated": sorted(repeated), "at": now}]
    )


def list_lessons(store: Store, state: str | None) -> tuple[Lesson, ...]:
    return tuple(lesson for lesson in store.lessons() if state is None or lesson.state == state)


def audit_store(
    store: Store, settings: Settings, now: float, path_exists: Callable[[str], bool] | None = None
) -> AuditReport:
    return audit(store.lessons(), store.events(), settings.audit, now, path_exists)


def extract(store: Store, sources: Sequence[Path], settings: Settings, now: float) -> ExtractReport:
    """Propose lessons from failure records. Safe to repeat: a record already counted changes nothing.

    Raises:
        LessonError: A source that was read before has vanished or shrunk; the store is left as it was.
    """
    with store.transaction() as transaction:
        texts = {str(path.resolve()): _read_lines(path) for path in sources}
        sizes = {name: None if lines is None else len(lines) for name, lines in texts.items()}
        missing = extraction.inspect_sources(transaction.marks, sizes)
        counts: Counter[str] = Counter()
        for lines in (lines for lines in texts.values() if lines is not None):
            records, skipped = extraction.parse_records(lines)
            counts["skipped"] += skipped
            for record in records:
                counts[_extract_one(transaction, record, settings, now)] += 1
        for name, size in sizes.items():
            if size is not None:
                transaction.marks[name] = size
    return ExtractReport(
        counts["created"],
        counts["updated"],
        counts["unchanged"],
        counts["ignored"],
        counts["skipped"],
        missing,
    )


def _extract_one(
    transaction: Transaction, record: extraction.FailureRecord, settings: Settings, now: float
) -> str:
    raw = extraction.to_raw_submission(record, settings.causes)
    if raw is None:
        return "ignored"
    try:
        submission = parse_submission(raw, settings.max_rule_chars)
        return transaction.apply(ledger.record(transaction.lessons, submission, now)).outcome
    except LessonError:
        return "ignored"


def _read_lines(path: Path) -> list[str] | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines

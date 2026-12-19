"""Where lessons live: one YAML file, a journal, an event log and read marks, changed under one lock."""

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import StateError
from astronous.common.files import append_line, exclusive_lock, once_free, read_json, write_json, write_text
from astronous.knowledge.lessons.ledger import Update
from astronous.knowledge.lessons.model import Lesson

_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_DUMPER = getattr(yaml, "CSafeDumper", yaml.SafeDumper)
"""The libyaml versions when installed: the same safe syntax, about twenty times faster on a large store."""


@dataclass
class Transaction:
    """The state seen by one writer. Nothing reaches the disk unless the block ends without an error."""

    lessons: tuple[Lesson, ...]
    marks: dict[str, int]
    journal: list[dict[str, Any]] = field(default_factory=list)

    def apply(self, update: Update) -> Update:
        self.lessons = update.lessons
        self.journal.extend(update.journal)
        return update


class Store:
    """Reading never creates anything; the first write creates the directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._lessons = directory / "lessons.yaml"
        self._journal = directory / "journal.jsonl"
        self._events = directory / "events.jsonl"
        self._marks = directory / "marks.json"

    def lessons(self) -> tuple[Lesson, ...]:
        data = self._read_document()
        entries = data.get("lessons", []) if isinstance(data, dict) else None
        if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
            raise StateError(
                f"{self._lessons} must hold a `lessons` list of mappings; fix or remove the file"
            )
        return tuple(Lesson.from_dict(item) for item in entries)

    def _read_document(self) -> Any:
        try:
            text = once_free(lambda: self._lessons.read_text(encoding="utf-8"), "read", self._lessons)
        except FileNotFoundError:
            return {}
        try:
            return yaml.load(text, Loader=_LOADER) or {}
        except yaml.YAMLError as error:
            raise StateError(
                f"{self._lessons} is not valid YAML ({error}); restore it from a backup"
            ) from error

    def events(self) -> tuple[dict[str, Any], ...]:
        """Return the injection and outcome events, oldest first."""
        try:
            lines = self._event_lines()
        except FileNotFoundError:
            return ()
        return tuple(self._parse_event(line) for line in lines if line.strip())

    def _event_lines(self) -> list[str]:
        return once_free(lambda: self._events.read_text(encoding="utf-8"), "read", self._events).split("\n")

    def add_events(self, events: Sequence[Mapping[str, Any]]) -> None:
        for event in events:
            append_line(self._events, json.dumps(event, ensure_ascii=False, sort_keys=True))

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        """Read, change and write under an exclusive lock, so two writers never lose each other's change."""
        with exclusive_lock(self.directory / "store.lock"):
            marks = read_json(self._marks, {})
            transaction = Transaction(self.lessons(), dict(marks))
            before = transaction.lessons
            yield transaction
            if transaction.lessons != before:
                self._save_lessons(transaction.lessons)
            if transaction.marks != marks:
                write_json(self._marks, transaction.marks)
            for entry in transaction.journal:
                append_line(self._journal, json.dumps(entry, ensure_ascii=False, sort_keys=True))

    def _save_lessons(self, lessons: Sequence[Lesson]) -> None:
        body = {"version": 1, "lessons": [asdict(lesson) for lesson in lessons]}
        write_text(self._lessons, yaml.dump(body, Dumper=_DUMPER, allow_unicode=True, sort_keys=False))

    def _parse_event(self, line: str) -> dict[str, Any]:
        try:
            event = json.loads(line)
        except ValueError as error:
            raise StateError(f"{self._events} has a line that is not JSON; remove that line") from error
        if not isinstance(event, dict) or "type" not in event:
            raise StateError(f"{self._events} has a line without a `type`; remove that line")
        return event

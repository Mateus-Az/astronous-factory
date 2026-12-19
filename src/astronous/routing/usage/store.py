"""Where usage state lives on disk, and the masking that keeps secrets out of it.

State is a few small files in one directory; every write is atomic, and corrupt state is an error, not empty.
"""

import json
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import fields, replace
from pathlib import Path
from typing import Any, TypeVar

from astronous.common import files
from astronous.common.errors import StateError
from astronous.routing.usage.model import Reading, Run

_SECRET = re.compile(
    r"[\w.+-]{1,64}@[\w-]+\.[\w.]+"
    r"|sk-[A-Za-z0-9_-]{8,}"
    r"|(?i:(?:token|password|secret|api[_-]?key|bearer)[\"']?\s*[=:]\s*[\"']?)[^\s\"',}]+"
)
_Item = TypeVar("_Item", Run, Reading)


def mask(text: str) -> str:
    """Hide e-mail addresses, keys and `token=value` pairs."""
    return _SECRET.sub("[hidden]", text)


def scrub(item: _Item) -> _Item:
    """Return the item with every text field masked, so a rewrite never creates a second key."""
    texts: dict[str, Any] = {
        f.name: mask(getattr(item, f.name)) for f in fields(item) if isinstance(getattr(item, f.name), str)
    }
    return replace(item, **texts)


class UsageStore:
    """The usage directory: runs, readings and the last reports."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the store for one read-merge-write, so two commands never overwrite each other's update."""
        with files.exclusive_lock(self.directory / ".lock"):
            yield

    def load_runs(self) -> list[Run]:
        return [self._build(Run.from_dict, record, "runs.jsonl") for record in self._records("runs.jsonl")]

    def load_readings(self) -> list[Reading]:
        return [
            self._build(Reading.from_dict, record, "readings.jsonl")
            for record in self._records("readings.jsonl")
        ]

    def save_runs(self, runs: Iterable[Run]) -> None:
        self._write_lines("runs.jsonl", (scrub(run).to_dict() for run in runs))

    def save_readings(self, readings: Iterable[Reading]) -> None:
        self._write_lines("readings.jsonl", (scrub(reading).to_dict() for reading in readings))

    def save_report(self, name: str, payload: dict[str, Any]) -> None:
        files.write_json(self.directory / name, payload)

    def _records(self, name: str) -> list[dict[str, Any]]:
        path = self.directory / name
        try:
            lines = files.once_free(lambda: path.read_text(encoding="utf-8"), "read", path).splitlines()
        except FileNotFoundError:
            return []
        try:
            return [json.loads(line) for line in lines if line.strip()]
        except ValueError as error:
            raise StateError(
                f"{path} has a line that is not JSON ({error}); remove it and collect again"
            ) from error

    def _build(self, builder: Any, record: dict[str, Any], name: str) -> Any:
        try:
            return builder(record)
        except ValueError as error:
            raise StateError(
                f"{self.directory / name}: {error}; remove the file and collect again"
            ) from error

    def _write_lines(self, name: str, records: Iterable[dict[str, Any]]) -> None:
        text = "".join(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n" for record in records)
        files.write_text(self.directory / name, text)

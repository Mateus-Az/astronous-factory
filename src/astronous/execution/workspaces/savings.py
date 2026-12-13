"""Remembers how long agents waited, and what they would have waited without the pool."""

from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import read_json, write_json
from astronous.execution.workspaces.model import Start


@dataclass(frozen=True)
class Waited:
    """The starts of one kind in one project."""

    starts: int = 0
    seconds: float = 0
    without_pool: float = 0
    """The same starts, each with the measured time of a plain checkout plus the prepare commands."""

    @property
    def average(self) -> float:
        return self.seconds / self.starts if self.starts else 0

    @property
    def saved(self) -> float:
        return self.without_pool - self.seconds


Savings = dict[str, dict[Start, Waited]]


class SavingsFile:
    """One small total per project and kind of start. The caller holds the pool's lock when it adds."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Savings:
        """Return the totals; a damaged file counts as empty, because no decision depends on it."""
        try:
            stored: Any = read_json(self._path, {})
            return {
                project: {Start(kind): Waited(**values) for kind, values in kinds.items()}
                for project, kinds in stored.items()
            }
        except (StateError, TypeError, ValueError, AttributeError):
            return {}

    def add(self, project: str, start: Start, seconds: float, without_pool: float) -> None:
        savings = self.read()
        kinds = savings.setdefault(project, {})
        before = kinds.get(start, Waited())
        kinds[start] = replace(
            before,
            starts=before.starts + 1,
            seconds=before.seconds + seconds,
            without_pool=before.without_pool + without_pool,
        )
        write_json(
            self._path,
            {
                name: {str(kind): asdict(item) for kind, item in value.items()}
                for name, value in savings.items()
            },
        )

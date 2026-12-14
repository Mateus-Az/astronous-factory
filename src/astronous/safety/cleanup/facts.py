"""What the factory says about its requests and batches. A missing or malformed file means "unknown", never "empty"."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import read_json

SECONDS_PER_MINUTE = 60


@dataclass(frozen=True)
class Batch:
    merged: bool
    sequence: int
    requests: tuple[str, ...]


@dataclass(frozen=True)
class Facts:
    readable: bool
    problem: str = ""
    age_minutes: float | None = None
    stages: Mapping[str, str] = field(default_factory=dict)
    batches: Mapping[str, Batch] = field(default_factory=dict)

    def stage(self, owner: str) -> str | None:
        return self.stages.get(owner)

    def is_stale(self, max_age_minutes: float) -> bool:
        """A file from the future is as old as one from the past: the clock moved, so its age is not known."""
        return not self.readable or self.age_minutes is None or abs(self.age_minutes) > max_age_minutes

    def in_use(self, owner: str, finished: frozenset[str]) -> str | None:
        """Return why the request may still be using a machine, or None when it is finished or unknown."""
        stage = self.stages.get(owner)
        if stage is not None and stage not in finished:
            return f"request {owner} is in stage {stage}"
        if owner in self._open_batches:
            return f"open batch {self._open_batches[owner]} lists request {owner}"
        return None

    def newest_merged(self, count: int) -> frozenset[str]:
        return frozenset(self._merged[max(0, len(self._merged) - count) :])

    @cached_property
    def _open_batches(self) -> Mapping[str, str]:
        """The first open batch, by name, of each request in one."""
        opened = sorted((name, batch) for name, batch in self.batches.items() if not batch.merged)
        return {request: name for name, batch in reversed(opened) for request in batch.requests}

    @cached_property
    def _merged(self) -> tuple[str, ...]:
        """Merged batches, oldest first."""
        merged = sorted((batch.sequence, name) for name, batch in self.batches.items() if batch.merged)
        return tuple(name for _, name in merged)


def load_facts(path: Path, now: float) -> Facts:
    """Read the facts file. Anything wrong with it gives an unreadable `Facts` that says what."""
    try:
        # The time first: facts rewritten in between look older than they are, and are refused instead of trusted.
        written_at = path.stat().st_mtime
        raw = read_json(path)
    except (StateError, OSError) as error:
        return Facts(readable=False, problem=str(error))
    try:
        stages, batches = _parse(raw)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return Facts(
            readable=False, problem=f"{path} has an unexpected shape ({error!r}); see docs/modules/cleanup.md"
        )
    age = (now - written_at) / SECONDS_PER_MINUTE
    return Facts(readable=True, age_minutes=age, stages=stages, batches=batches)


def _parse(raw: Any) -> tuple[dict[str, str], dict[str, Batch]]:
    stages = {str(name): _text(item["stage"]) for name, item in raw["requests"].items()}
    batches = {
        str(name): Batch(
            _flag(item["merged"]), int(item["sequence"]), tuple(map(str, item.get("requests", [])))
        )
        for name, item in raw.get("batches", {}).items()
    }
    return stages, batches


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("a stage must be text")
    return value


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise TypeError("`merged` must be true or false")
    return value

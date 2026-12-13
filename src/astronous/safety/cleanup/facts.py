"""What the factory says about its requests and batches. A missing or malformed file means "unknown", never "empty"."""

from collections.abc import Mapping
from dataclasses import dataclass, field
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
        return not self.readable or self.age_minutes is None or self.age_minutes > max_age_minutes

    def in_use(self, owner: str, finished: frozenset[str]) -> str | None:
        """Return why the request may still be using a machine, or None when it is finished or unknown."""
        stage = self.stages.get(owner)
        if stage is not None and stage not in finished:
            return f"request {owner} is in stage {stage}"
        for name, batch in sorted(self.batches.items()):
            if not batch.merged and owner in batch.requests:
                return f"open batch {name} lists request {owner}"
        return None

    def newest_merged(self, count: int) -> frozenset[str]:
        merged = sorted((b.sequence, name) for name, b in self.batches.items() if b.merged)
        return frozenset(name for _, name in merged[len(merged) - count :] if count)


def load_facts(path: Path, now: float) -> Facts:
    """Read the facts file. Anything wrong with it gives an unreadable `Facts` that says what."""
    try:
        raw = read_json(path)
    except StateError as error:
        return Facts(readable=False, problem=str(error))
    if raw is None:
        return Facts(readable=False, problem=f"{path} does not exist")
    try:
        stages, batches = _parse(raw)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        return Facts(
            readable=False, problem=f"{path} has an unexpected shape ({error!r}); see docs/modules/cleanup.md"
        )
    age = (now - path.stat().st_mtime) / SECONDS_PER_MINUTE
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

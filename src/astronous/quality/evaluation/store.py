"""Keeps results by the exact configuration and case that produced them, and what a campaign spent.

One file per run, replaced in one step, so a crash loses at most the runs in progress.
"""

import json
import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from astronous.common import files
from astronous.common.errors import StateError
from astronous.common.locks import try_lock
from astronous.quality.evaluation.model import RunResult
from astronous.quality.evaluation.trees import discard

ID_LENGTH = 16
"""Hexadecimal digits of a hash in names: 64 bits, enough for any number of configurations."""


class Store:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.work_folder = folder / "work"

    @contextmanager
    def writing(self) -> Iterator[None]:
        """Hold the folder for one campaign, and clear what a killed one left in `work/`.

        Raises:
            StateError: Another process holds it.
        """
        self.folder.mkdir(parents=True, exist_ok=True)
        with (self.folder / "lock").open("a") as stream:
            try:
                try_lock(stream)
            except BlockingIOError as error:
                raise StateError(
                    f"another campaign is running in {self.folder}; run this again when it ends, "
                    "and it reuses the finished runs, or choose another --state-dir"
                ) from error
            discard(self.work_folder)
            yield

    def describe(self, configuration: str, description: Mapping[str, Any]) -> None:
        """Keep what a configuration hash stands for."""
        path = self.folder / "configurations" / f"{configuration[:ID_LENGTH]}.json"
        if not path.exists():
            files.write_json(path, dict(description))

    def load(self, run_id: str) -> RunResult | None:
        value = files.read_json(self._path(run_id))
        return None if value is None else RunResult.from_dict(value)

    def save(self, result: RunResult) -> None:
        files.write_json(self._path(result.run_id), result.to_dict())

    def ledger(self, campaign: str) -> "Ledger":
        return Ledger(self.folder / "campaigns" / f"{campaign}.jsonl")

    def look(self, comparison: str, data: str) -> int:
        """Return how many times this comparison was read with different data, this time included."""
        path = self.folder / "comparisons" / f"{comparison[:ID_LENGTH]}.json"
        with files.exclusive_lock(path.with_suffix(".lock")):
            seen: list[str] = files.read_json(path, [])
            if data not in seen:
                seen.append(data)
                files.write_json(path, seen)
            return seen.index(data) + 1

    def _path(self, run_id: str) -> Path:
        return self.folder / "runs" / f"{run_id}.json"


class Ledger:
    """What a campaign spent. A run that started and never ended is charged in full: its cost is unknown."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def start(self, token: str, reserved: float) -> None:
        """Record a run before its agent starts; `token` is unique to this attempt."""
        self._append({"token": token, "reserved": reserved})

    def end(self, token: str, cost: float) -> None:
        self._append({"token": token, "cost": cost})

    def spent(self) -> float:
        """Sum the entries. A line cut by a crash is skipped: a cut start never ran, a cut end stays reserved."""
        charges: dict[str, float] = {}
        if not self._path.exists():
            return 0.0
        with self._path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    entry = json.loads(line)
                    charges[entry["token"]] = float(entry.get("cost", entry.get("reserved", 0.0)))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
        return math.fsum(charges.values())

    def _append(self, entry: Mapping[str, Any]) -> None:
        # The leading newline keeps this entry whole when a crash cut the previous one.
        files.append_line(self._path, "\n" + json.dumps(entry, sort_keys=True))

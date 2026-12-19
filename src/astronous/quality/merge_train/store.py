"""Batches and the ledger of finished branches, on disk. Only live batches are read on every cycle."""

import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import TypeVar

from astronous.common.clock import Clock
from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json
from astronous.common.locks import try_lock
from astronous.quality.merge_train.errors import MergeTrainError
from astronous.quality.merge_train.model import Batch, LedgerEntry

_Result = TypeVar("_Result")
_BUSY_TRIES = 20
_BUSY_PAUSE_S = 0.05


class Store:
    """`live/` holds open and held batches, `closed/` the rest, `ledger.json` the last outcome per branch."""

    def __init__(self, directory: Path, clock: Clock) -> None:
        self._directory = directory
        self._clock = clock

    def train_lock(self) -> AbstractContextManager[None]:
        """Serialize planning, choosing, approving and rejecting. Never held while something is built."""
        return exclusive_lock(self._directory / "train.lock")

    @contextmanager
    def lane_lock(self, lane: int) -> Iterator[bool]:
        """Try to own a lane for the block. Yields False at once when another process has it."""
        self._directory.mkdir(parents=True, exist_ok=True)
        with (self._directory / f"lane-{lane}.lock").open("a") as stream:
            try:
                try_lock(stream)
            except BlockingIOError:
                yield False
            else:
                yield True

    def live(self) -> tuple[Batch, ...]:
        found = (self._find("live", number) for number in self._numbers("live"))
        return tuple(batch for batch in found if batch and not self.is_closed(batch.number))

    def is_closed(self, number: int) -> bool:
        return self._path("closed", number).exists()

    def half_closed(self) -> tuple[int, ...]:
        """Return the closed batches whose live file is still there, because `forget_live` did not run."""
        return tuple(number for number in self._numbers("live") if self.is_closed(number))

    def recent(self, count: int) -> tuple[Batch, ...]:
        """Return the last `count` batches, live or closed, oldest first."""
        numbers = sorted({*self._numbers("live"), *self._numbers("closed")})
        return tuple(self.get(number) for number in numbers[-count:])

    def get(self, number: int) -> Batch:
        # A crash while closing may leave both files; the closed one is the later. It is looked up again because
        # another process may close the batch between the first two looks.
        for place in ("closed", "live", "closed"):
            if batch := self._find(place, number):
                return batch
        raise MergeTrainError(f"there is no batch {number}; `status` lists them")

    def next_number(self) -> int:
        return max([0, *self._numbers("live"), *self._numbers("closed")]) + 1

    def save(self, batch: Batch) -> Batch:
        stamped = replace(batch, updated_at=self._clock())
        _patiently(lambda: write_json(self._path("live", batch.number), stamped.to_dict()))
        return stamped

    def close(self, batch: Batch, outcomes: dict[str, LedgerEntry]) -> Batch:
        """Record the end of a batch and what happened to its branches. Safe to repeat.

        The live file stays until `forget_live`, so that a crash in between is noticed and finished.
        """
        stamped = replace(batch, updated_at=self._clock())
        if outcomes:
            entries = {name: asdict(entry) for name, entry in (self.ledger() | outcomes).items()}
            _patiently(lambda: write_json(self._directory / "ledger.json", entries))
        _patiently(lambda: write_json(self._path("closed", batch.number), stamped.to_dict()))
        return stamped

    def forget_live(self, number: int) -> None:
        _patiently(lambda: self._path("live", number).unlink(missing_ok=True))

    def ledger(self) -> dict[str, LedgerEntry]:
        stored = _patiently(lambda: read_json(self._directory / "ledger.json", {}))
        try:
            return {name: LedgerEntry.from_dict(entry) for name, entry in stored.items()}
        except (KeyError, TypeError, ValueError) as error:
            raise StateError(f"{self._directory / 'ledger.json'} is malformed: {error!r}") from error

    def _numbers(self, place: str) -> list[int]:
        return sorted(
            int(path.stem) for path in (self._directory / place).glob("*.json") if path.stem.isdigit()
        )

    def _path(self, place: str, number: int) -> Path:
        return self._directory / place / f"{number}.json"

    def _find(self, place: str, number: int) -> Batch | None:
        """Read a batch, or return None when its file is not there: another process may close it at any time."""
        path = self._path(place, number)
        data = _patiently(lambda: read_json(path))
        if data is None and not path.exists():
            return None
        if not isinstance(data, dict):
            raise StateError(f"{path} does not hold a batch; restore it or remove it")
        return Batch.from_dict(data)


def _patiently(action: Callable[[], _Result]) -> _Result:
    """Try again for a second: Windows refuses to replace, read or delete a file while another lane uses it."""
    for _ in range(_BUSY_TRIES):
        try:
            return action()
        except PermissionError:
            time.sleep(_BUSY_PAUSE_S)
    return action()

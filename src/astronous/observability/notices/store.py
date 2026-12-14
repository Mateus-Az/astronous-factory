"""Keeps the ledger on disk. Writes are atomic and one process at a time changes it."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json
from astronous.observability.notices.model import Entry, Ledger

_ENTRY_FIELDS = set(Entry.__dataclass_fields__)


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def state(self) -> Path:
        return self.root / "state.json"

    @property
    def lock(self) -> Path:
        return self.root / "state.lock"


@contextmanager
def locked(layout: Layout) -> Iterator[None]:
    with exclusive_lock(layout.lock):
        yield


def load(layout: Layout) -> Ledger:
    """Return the stored ledger, or an empty one.

    Raises:
        StateError: The file is not a valid ledger. It is never read as empty.
    """
    raw = read_json(layout.state, None)
    if raw is None:
        return Ledger()
    try:
        return Ledger({reason: _entry(reason, record) for reason, record in raw["entries"].items()})
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise StateError(
            f"{layout.state} is not a valid ledger ({error!r}); restore it from a backup or remove it"
        ) from error


def save(layout: Layout, ledger: Ledger) -> None:
    write_json(
        layout.state, {"entries": {reason: asdict(entry) for reason, entry in sorted(ledger.entries.items())}}
    )


def _entry(reason: str, record: dict[str, Any]) -> Entry:
    if set(record) != _ENTRY_FIELDS or record["reason"] != reason:
        raise ValueError(f"entry {reason}")
    return Entry(**record)

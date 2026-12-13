"""Keeps the ledger on disk. Writes are atomic and one process at a time changes it."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from astronous.common.errors import StateError
from astronous.common.files import exclusive_lock, read_json, write_json
from astronous.observability.signals.model import Case, Ledger

_CASE_FIELDS = tuple(Case.__dataclass_fields__)


@dataclass(frozen=True)
class Layout:
    root: Path

    @property
    def state(self) -> Path:
        return self.root / "state.json"

    @property
    def lock(self) -> Path:
        return self.root / "state.lock"

    @property
    def outbox(self) -> Path:
        return self.root / "outbox"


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
        return _parse(raw)
    except (KeyError, TypeError, ValueError) as error:
        raise StateError(
            f"{layout.state} is not a valid ledger ({error!r}); restore it from a backup or remove it"
        ) from error


def save(layout: Layout, ledger: Ledger) -> None:
    write_json(layout.state, _dump(ledger))


def _dump(ledger: Ledger) -> dict[str, Any]:
    return {
        "cases": {cause: asdict(case) for cause, case in sorted(ledger.cases.items())},
        "opened": list(ledger.opened),
        "last_read": dict(sorted(ledger.last_read.items())),
        "baselines": {name: list(values) for name, values in sorted(ledger.baselines.items())},
    }


def _parse(raw: Any) -> Ledger:
    cases = {cause: _case(cause, record) for cause, record in raw["cases"].items()}
    return Ledger(
        cases=cases,
        opened=tuple(float(moment) for moment in raw["opened"]),
        last_read={str(name): float(moment) for name, moment in raw["last_read"].items()},
        baselines={
            str(name): tuple(float(value) for value in values) for name, values in raw["baselines"].items()
        },
    )


def _case(cause: str, record: dict[str, Any]) -> Case:
    if (
        set(record) != set(_CASE_FIELDS)
        or record["cause"] != cause
        or record["status"] not in ("open", "closed")
    ):
        raise ValueError(f"case {cause}")
    return Case(**record)

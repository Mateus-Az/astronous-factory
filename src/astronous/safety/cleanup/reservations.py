"""Reads the slot reservations that the machine router writes. Cleanup only reads them: an expired one is a trail
to a process nobody owns any more."""

from dataclasses import dataclass
from pathlib import Path

from astronous.common.errors import StateError
from astronous.common.files import read_json


@dataclass(frozen=True)
class Reservation:
    machine: str
    owner: str
    pid: int
    process_started_at: float
    expires_at: float


def load_reservations(path: Path) -> list[Reservation]:
    """Return every reservation in the file, or none when the file does not exist.

    Raises:
        StateError: The file is not a list of reservations with `machine_id`, `owner`, `pid`,
            `process_started_at` and `expires_at`.
    """
    raw = read_json(path, [])
    try:
        return [
            Reservation(
                str(item["machine_id"]),
                str(item["owner"]),
                int(item["pid"]),
                float(item["process_started_at"]),
                float(item["expires_at"]),
            )
            for item in raw
        ]
    except (KeyError, TypeError, ValueError) as error:
        raise StateError(
            f"{path} is not a list of reservations ({error!r}); restore it or remove it"
        ) from error

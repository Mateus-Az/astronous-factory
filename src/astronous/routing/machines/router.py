"""Connects the machine decisions to their stored state. Every change to a state file happens under its lock."""

from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, TypeVar, cast

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import ConfigError, StateError
from astronous.common.files import exclusive_lock, read_json, write_json
from astronous.routing.machines import diagnosis, idleness, reservations, selection
from astronous.routing.machines.fleet import Fleet
from astronous.routing.machines.model import (
    Availability,
    Catalog,
    RecentChoice,
    Reservation,
    ReservationRequest,
    Sample,
    State,
    WorkRequest,
)
from astronous.routing.machines.records import Record, build

Samples = Mapping[str, Sample]
_Stamp = tuple[int, int, int]
_Parsed = TypeVar("_Parsed")
_CHOICES, _RESERVATIONS, _ACTIVITY, _AVAILABILITY = "choices", "reservations", "activity", "availability"


class MachineRouter:
    """Answers and remembers. State lives in `<root>/*.json`, one file per subject."""

    # LIMIT: each subject is one small file rewritten on change; move to the coordinator's database when several
    # thousand reservations are live at once.

    def __init__(self, root: Path, catalog: Catalog, clock: Clock = system_clock) -> None:
        self._root = root
        self._catalog = catalog
        self._clock = clock
        self._parsed_files: dict[Path, tuple[_Stamp, Any]] = {}

    def choose(self, request: WorkRequest, samples: Samples) -> selection.Choice:
        """Choose a machine and remember it, so a request in the same second does not pile onto it."""
        with exclusive_lock(self._lock(_CHOICES)):
            fleet = self._fleet(samples)
            choice = selection.choose(request, fleet)
            if choice.machine_id:
                window = self._catalog.policy.recent_choice_seconds
                recent = [item for item in fleet.recent_choices if fleet.now - item.chosen_at < window]
                self._save(_CHOICES, [*recent, RecentChoice(choice.machine_id, fleet.now)])
        return choice

    def reserve(self, request: ReservationRequest) -> Reservation | None:
        """Take a slot, or return None when there is none. Two callers never get the same slot."""
        with exclusive_lock(self._lock(_RESERVATIONS)):
            now, existing = self._clock(), self._load(_RESERVATIONS, Reservation)
            reservation = reservations.reserve(request, self._catalog, existing, now)
            if reservation:
                kept = reservations.without_forgotten(existing, self._catalog, now)
                self._save(_RESERVATIONS, [*kept, reservation])
        return reservation

    def release(self, reservation_id: str) -> bool:
        """Give a slot back. Return False when the reservation no longer exists, which is not an error."""
        with exclusive_lock(self._lock(_RESERVATIONS)):
            existing = self._load(_RESERVATIONS, Reservation)
            kept = [item for item in existing if item.id != reservation_id]
            if len(kept) < len(existing):
                self._save(_RESERVATIONS, kept)
        return len(kept) < len(existing)

    def reservations(self) -> list[Reservation]:
        """Return every stored reservation, expired ones included: they lead to orphan processes."""
        return self._load(_RESERVATIONS, Reservation)

    def set_state(self, machine_id: str, state: State, reason: str = "") -> Availability:
        """Record what a person or a setup script knows about a machine."""

        def change(current: Availability) -> Availability:
            # Repeating "preparing" must not push its deadline forward.
            since = current.since if current.state == state else self._clock()
            return Availability(state, since, reason)

        return self._change_availability(machine_id, change)

    def record_probe(self, machine_id: str, succeeded: bool) -> Availability:
        """Record whether the machine answered. One success clears every earlier failure."""

        def change(current: Availability) -> Availability:
            failures = 0 if succeeded else current.probe_failures + 1
            return replace(current, probe_failures=failures, probed_at=self._clock())

        return self._change_availability(machine_id, change)

    def record_samples(self, samples: Samples) -> dict[str, idleness.Activity]:
        """Advance the idle count of each machine. Call it at least once per `max_sample_gap_seconds`."""
        with exclusive_lock(self._lock(_ACTIVITY)):
            activity = self._track(self._fleet(samples))
            write_json(self._file(_ACTIVITY), {name: asdict(item) for name, item in activity.items()})
        return activity

    def idle_report(self, samples: Samples, queue: Mapping[str, int] | None = None) -> idleness.IdleReport:
        """Report paid machines standing idle; see `idleness.report` for `queue`."""
        for work in queue or {}:
            self._catalog.work_kind(work)
        fleet = self._fleet(samples)
        return idleness.report(self._track(fleet), fleet, queue)

    def diagnose(self, samples: Samples) -> list[diagnosis.MachineHealth]:
        return diagnosis.diagnose(self._fleet(samples))

    def _fleet(self, samples: Samples) -> Fleet:
        return Fleet(
            self._catalog,
            samples,
            self._clock(),
            self._load_by_machine(_AVAILABILITY, Availability),
            self._load(_RESERVATIONS, Reservation),
            self._load(_CHOICES, RecentChoice),
        )

    def _track(self, fleet: Fleet) -> dict[str, idleness.Activity]:
        return idleness.track(self._load_by_machine(_ACTIVITY, idleness.Activity), fleet)

    def _change_availability(
        self, machine_id: str, change: Callable[[Availability], Availability]
    ) -> Availability:
        self._catalog.machine(machine_id)
        with exclusive_lock(self._lock(_AVAILABILITY)):
            stored = self._load_by_machine(_AVAILABILITY, Availability)
            stored[machine_id] = change(stored.get(machine_id, Availability()))
            write_json(self._file(_AVAILABILITY), {name: asdict(item) for name, item in stored.items()})
        return stored[machine_id]

    def _load(self, subject: str, record: type[Record]) -> list[Record]:
        path = self._file(subject)

        def parse() -> list[Record]:
            items = read_json(path, [])
            if not isinstance(items, list):
                raise StateError(f"{path} must hold a list; restore it from a backup or remove it")
            return [_restore(record, item, path) for item in items]

        return list(self._parsed(path, parse))

    def _load_by_machine(self, subject: str, record: type[Record]) -> dict[str, Record]:
        path = self._file(subject)

        def parse() -> dict[str, Record]:
            items = read_json(path, {})
            if not isinstance(items, dict):
                raise StateError(f"{path} must hold an object; restore it from a backup or remove it")
            return {name: _restore(record, item, path) for name, item in items.items()}

        return dict(self._parsed(path, parse))

    def _parsed(self, path: Path, parse: Callable[[], _Parsed]) -> _Parsed:
        """Reuse what was parsed while the file is the same one.

        Files are replaced whole, so a new inode, time or size means new content. Parsing a thousand
        stored records on every request is the cost this avoids.
        """
        stamp = _stamp(path)
        known = self._parsed_files.get(path)
        if stamp is not None and known is not None and known[0] == stamp:
            return cast(_Parsed, known[1])
        value = parse()
        if stamp is not None:
            self._parsed_files[path] = (stamp, value)
        return value

    def _save(self, subject: str, items: list[Any]) -> None:
        write_json(self._file(subject), [asdict(item) for item in items])

    def _file(self, subject: str) -> Path:
        return self._root / f"{subject}.json"

    def _lock(self, subject: str) -> Path:
        return self._root / f".{subject}.lock"


def _stamp(path: Path) -> _Stamp | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_mtime_ns, info.st_size


def _restore(record: type[Record], item: object, path: Path) -> Record:
    try:
        return build(record, item, str(path))
    except ConfigError as error:
        raise StateError(f"{error}; restore the file from a backup or remove it") from error

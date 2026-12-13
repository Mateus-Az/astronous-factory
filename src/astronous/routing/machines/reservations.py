"""Slot reservations with an owner and a deadline. Pure: the store runs these under a lock."""

from collections.abc import Sequence
from dataclasses import asdict
from itertools import count

from astronous.common.errors import ConfigError
from astronous.routing.machines.model import Catalog, Reservation, ReservationRequest
from astronous.routing.machines.records import build


def reserve(
    request: ReservationRequest, catalog: Catalog, existing: Sequence[Reservation], now: float
) -> Reservation | None:
    """Return a reservation for the lowest slot without a live one, or None when every slot is taken.

    Raises:
        ConfigError: The machine or the kind of work does not exist, or the owner, pid or time is not usable.
    """
    _check(request)
    uses_gpu = catalog.work_kind(request.work).uses_gpu
    slot = _free_slot(request, catalog, existing, now)
    if slot is None:
        return None
    pool = "gpu" if uses_gpu else "cpu"
    return Reservation(
        id=f"{request.machine_id}-{pool}-{slot}-{int(now)}-{request.pid}",
        machine_id=request.machine_id,
        uses_gpu=uses_gpu,
        slot=slot,
        work=request.work,
        owner=request.owner,
        pid=request.pid,
        process_started_at=request.process_started_at,
        expires_at=now + request.seconds,
    )


def without_forgotten(existing: Sequence[Reservation], catalog: Catalog, now: float) -> list[Reservation]:
    """Drop reservations expired for so long that nobody will use them to find an orphan process."""
    kept_seconds = catalog.policy.expired_reservation_kept_hours * 3600
    return [item for item in existing if now - item.expires_at <= kept_seconds]


def _check(request: ReservationRequest) -> None:
    # What is stored here must be readable later: one bad number would block every reservation.
    build(ReservationRequest, asdict(request), "reservation")
    if not request.owner or not request.pid or not request.seconds:
        raise ConfigError("reservation: owner, pid and seconds must not be empty or zero")


def _free_slot(
    request: ReservationRequest, catalog: Catalog, existing: Sequence[Reservation], now: float
) -> int | None:
    machine = catalog.machine(request.machine_id)
    uses_gpu = catalog.work_kind(request.work).uses_gpu
    taken = {
        item.slot
        for item in existing
        if (item.machine_id, item.uses_gpu) == (machine.id, uses_gpu) and item.expires_at > now
    }
    limit = machine.slot_limit(uses_gpu)
    if limit is None:
        return next(slot for slot in count(1) if slot not in taken)
    total = limit + (machine.urgent_slots if request.urgent else 0)
    if len(taken) >= total:
        return None
    return next((slot for slot in range(1, total + 1) if slot not in taken), None)

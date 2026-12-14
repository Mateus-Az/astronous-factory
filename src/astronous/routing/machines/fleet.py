"""One consistent view of the machines at one instant. Derives slots, queue and freshness; chooses nothing."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property

from astronous.routing.machines.model import (
    Availability,
    Catalog,
    Machine,
    RecentChoice,
    Reservation,
    Sample,
)


@dataclass(frozen=True)
class Slots:
    free: float
    total: int


@dataclass(frozen=True)
class Fleet:
    """Everything a decision may look at, the time included."""

    catalog: Catalog
    samples: Mapping[str, Sample]
    now: float
    availability: Mapping[str, Availability] = field(default_factory=dict)
    reservations: Sequence[Reservation] = ()
    recent_choices: Sequence[RecentChoice] = ()

    def is_fresh(self, sample: Sample) -> bool:
        """Compare by distance: a clock running ahead must not make an old reading look new."""
        if sample.measured_at is None:
            return False
        return abs(self.now - sample.measured_at) <= self.catalog.policy.max_sample_age_seconds

    def queue(self, machine: Machine) -> float:
        """Return the measured queue plus the work sent too recently for the readings to show."""
        sample = self.samples.get(machine.id)
        return (sample.queue or 0 if sample else 0) + self._just_chosen[machine.id]

    def slots_used(self, machine: Machine, uses_gpu: bool) -> float:
        """Return the larger of readings and live reservations: readings lag behind a job that just started."""
        sample = self.samples.get(machine.id)
        measured = (sample.gpu_slots_used if uses_gpu else sample.cpu_slots_used) if sample else None
        return max(measured or 0, self._reserved[machine.id, uses_gpu])

    def slots(self, machine: Machine, uses_gpu: bool, urgent: bool) -> Slots | None:
        """Return free and total slots, or None when the catalog sets no limit."""
        limit = machine.slot_limit(uses_gpu)
        if limit is None:
            return None
        total = limit + (machine.urgent_slots if urgent else 0)
        return Slots(max(0, total - self.slots_used(machine, uses_gpu)), total)

    @property
    def unlisted(self) -> list[str]:
        """Return machines that report readings and are missing from the catalog."""
        return sorted(self.samples.keys() - self.catalog.machines.keys())

    @cached_property
    def _reserved(self) -> Counter[tuple[str, bool]]:
        live = (item for item in self.reservations if item.expires_at > self.now)
        return Counter((item.machine_id, item.uses_gpu) for item in live)

    @cached_property
    def _just_chosen(self) -> Counter[str]:
        window = self.catalog.policy.recent_choice_seconds
        recent = (item for item in self.recent_choices if 0 <= self.now - item.chosen_at < window)
        return Counter(item.machine_id for item in recent)

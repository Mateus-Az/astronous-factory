"""Behavior of the machine router: who may work, who is chosen, who stands idle and what survives a restart."""

import contextlib
import io
import json
import random
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from astronous.common.errors import ConfigError, StateError
from astronous.routing.machines import MachineRouter, ReservationRequest, WorkRequest, main
from astronous.routing.machines.diagnosis import MachineHealth, diagnose
from astronous.routing.machines.fleet import Fleet
from astronous.routing.machines.idleness import Activity, IdleReport, report, track
from astronous.routing.machines.model import Availability, Catalog, RecentChoice, Reservation, Sample
from astronous.routing.machines.selection import Choice, choose
from astronous.routing.machines.settings import load_samples, parse_catalog, parse_sample

NOW = 1_800_000_000.0
KINDS = {
    "build": {},
    "test": {},
    "capture": {"uses_gpu": True},
    "gpu_test": {"uses_gpu": True},
    "benchmark": {"measures_time": True},
}


def machine(machine_id: str, **changes: Any) -> dict[str, Any]:
    entry = {
        "id": machine_id,
        "host": f"{machine_id}-host",
        "gpu_host": f"{machine_id}-gpu",
        "environment": "linux-a",
        "work": list(KINDS),
        "max_jobs": 15,
    }
    return {**entry, **changes}


def catalog(*machines: dict[str, Any], **policy: Any) -> Catalog:
    policy = {"reference_environment": "linux-a", **policy}
    return parse_catalog({"work_kinds": KINDS, "policy": policy, "machines": list(machines)}, "test")


def reading(**changes: Any) -> dict[str, Any]:
    values = {
        "measured_at": NOW,
        "reachable": True,
        "load1": 1,
        "cpu_count": 30,
        "cpu_percent": 2,
        "gpu_percent": 0,
        "free_memory_gb": 60,
        "free_disk_gb": 50,
        "free_gpu_memory_gb": 20,
        "queue": 0,
    }
    return {**values, **changes}


def sample(**changes: Any) -> Sample:
    return parse_sample(reading(**changes))


def rejected(choice: Choice) -> dict[str, str]:
    return {item.machine_id: item.reason for item in choice.rejected}


class SelectionTest(unittest.TestCase):
    def test_idle_paid_machine_wins_over_the_busy_one(self) -> None:
        fleet = Fleet(
            catalog(machine("machine-a", paid=True), machine("machine-b", paid=True)),
            {"machine-a": sample(cpu_count=48, load1=26, cpu_percent=55, queue=2), "machine-b": sample()},
            NOW,
        )
        choice = choose(WorkRequest("build"), fleet)
        self.assertEqual((choice.machine_id, choice.host), ("machine-b", "machine-b-host"))
        self.assertIn("paid and idle", choice.reason)
        self.assertEqual([item.machine_id for item in choice.alternatives], ["machine-a"])

    def test_idle_bonus_goes_only_to_paid_machines(self) -> None:
        machines = catalog(machine("machine-a"), machine("machine-b", hourly_cost=0.5))
        samples = {"machine-a": sample(load1=0, cpu_percent=0), "machine-b": sample(load1=3, cpu_percent=10)}
        self.assertEqual(choose(WorkRequest("build"), Fleet(machines, samples, NOW)).machine_id, "machine-b")

    def test_same_facts_in_any_order_give_the_same_choice(self) -> None:
        entries = [machine(f"machine-{index}") for index in range(8)]
        samples = {entry["id"]: sample(load1=index % 3) for index, entry in enumerate(entries)}
        expected = choose(WorkRequest("build"), Fleet(catalog(*entries), samples, NOW))
        for seed in range(5):
            shuffled = random.Random(seed).sample(entries, len(entries))
            readings = dict(random.Random(seed).sample(sorted(samples.items()), len(samples)))
            self.assertEqual(choose(WorkRequest("build"), Fleet(catalog(*shuffled), readings, NOW)), expected)

    def test_gpu_work_goes_to_the_gpu_host_and_only_where_listed(self) -> None:
        container = machine("machine-a", work=["build", "capture"])
        samples = {"machine-a": sample(), "machine-b": sample(cpu_percent=40, load1=5, cpu_count=12)}
        fleet = Fleet(catalog(container, machine("machine-b")), samples, NOW)
        self.assertEqual(choose(WorkRequest("capture"), fleet).host, "machine-a-gpu")
        choice = choose(WorkRequest("gpu_test"), fleet)
        self.assertEqual(
            (choice.machine_id, rejected(choice)), ("machine-b", {"machine-a": "does not do gpu_test"})
        )

    def test_busy_gpu_with_free_cpu_is_not_headroom_for_gpu_work(self) -> None:
        samples = {
            "machine-a": sample(gpu_percent=96),
            "machine-b": sample(gpu_percent=20, cpu_percent=30, load1=9),
        }
        fleet = Fleet(catalog(machine("machine-a"), machine("machine-b")), samples, NOW)
        self.assertEqual(choose(WorkRequest("capture"), fleet).machine_id, "machine-b")
        self.assertEqual(choose(WorkRequest("build"), fleet).machine_id, "machine-a")

    def test_machine_with_only_slots_measured_loses_to_measured_headroom(self) -> None:
        blind = machine("machine-a", cpu_slots=2, minimum_free={"disk_gb": None, "memory_gb": None})
        only_slots = parse_sample({"measured_at": NOW, "reachable": True})
        machines = catalog(blind, machine("machine-b"))
        free = Fleet(machines, {"machine-a": only_slots, "machine-b": sample(load1=13, cpu_percent=45)}, NOW)
        busy = Fleet(machines, {"machine-a": only_slots, "machine-b": sample(load1=29, cpu_percent=99)}, NOW)
        self.assertEqual(choose(WorkRequest("build"), free).alternatives[0].headroom, 0.3)
        self.assertEqual(choose(WorkRequest("build"), busy).machine_id, "machine-a")

    def test_jobs_are_limited_by_memory_then_processors(self) -> None:
        def jobs(entry: dict[str, Any], **changes: Any) -> int | None:
            fleet = Fleet(catalog(entry), {"machine-a": sample(**changes)}, NOW)
            return choose(WorkRequest("build"), fleet).jobs

        self.assertEqual(jobs(machine("machine-a"), free_memory_gb=10), 4)
        self.assertEqual(jobs(machine("machine-a")), 15)
        self.assertEqual(jobs(machine("machine-a"), cpu_count=8), 8)
        self.assertEqual(jobs(machine("machine-a", memory_per_job_gb=5), free_memory_gb=7), 2)

    def test_work_sent_moments_ago_counts_as_queue(self) -> None:
        machines = catalog(machine("machine-a", paid=True), machine("machine-b", paid=True))
        samples = {"machine-a": sample(), "machine-b": sample()}

        def chosen(seconds_ago: float) -> str | None:
            recent = [RecentChoice("machine-a", NOW - seconds_ago)]
            return choose(
                WorkRequest("build"), Fleet(machines, samples, NOW, recent_choices=recent)
            ).machine_id

        self.assertEqual((chosen(10), chosen(500)), ("machine-b", "machine-a"))

    def test_queue_divides_headroom(self) -> None:
        samples = {"machine-a": sample(queue=1), "machine-b": sample(load1=9, cpu_percent=30)}
        fleet = Fleet(catalog(machine("machine-a"), machine("machine-b")), samples, NOW)
        self.assertEqual(choose(WorkRequest("build"), fleet).machine_id, "machine-b")

    def test_equal_headroom_goes_to_the_shorter_queue_then_to_more_processors(self) -> None:
        unmeasured = {"load1": None, "cpu_percent": None}
        slots = [machine("machine-a", cpu_slots=4), machine("machine-b", cpu_slots=4)]
        samples = {
            "machine-a": sample(**unmeasured, queue=1),
            "machine-b": sample(**unmeasured, cpu_slots_used=2),
        }
        self.assertEqual(
            choose(WorkRequest("build"), Fleet(catalog(*slots), samples, NOW)).machine_id, "machine-b"
        )
        samples = {"machine-a": sample(load1=0, cpu_count=16), "machine-b": sample(load1=0, cpu_count=32)}
        fleet = Fleet(catalog(machine("machine-a"), machine("machine-b")), samples, NOW)
        self.assertEqual(choose(WorkRequest("build"), fleet).machine_id, "machine-b")


class CapacityTest(unittest.TestCase):
    """The free fraction alone favors a small idle machine; what the work gets is cores times speed."""

    def pick(self, busy: dict[str, Any], idle: dict[str, Any]) -> str | None:
        fleet = Fleet(
            catalog(machine("machine-a"), machine("machine-b")),
            {"machine-a": sample(**busy), "machine-b": sample(**idle)},
            NOW,
        )
        return choose(WorkRequest("build"), fleet).machine_id

    def test_a_busy_large_machine_beats_an_idle_small_one(self) -> None:
        busy_48 = {"cpu_count": 48, "load1": 34, "cpu_percent": 70}
        idle_12 = {"cpu_count": 12, "load1": 0, "cpu_percent": 0}
        self.assertEqual("machine-a", self.pick(busy_48, idle_12))

    def test_a_large_machine_that_is_nearly_full_loses_to_an_idle_small_one(self) -> None:
        full_48 = {"cpu_count": 48, "load1": 46, "cpu_percent": 96}
        idle_12 = {"cpu_count": 12, "load1": 0, "cpu_percent": 0}
        self.assertEqual("machine-b", self.pick(full_48, idle_12))

    def test_measured_build_speed_can_outweigh_the_number_of_cores(self) -> None:
        slow_48 = {"cpu_count": 48, "load1": 34, "cpu_percent": 70, "build_speed": 1.0}
        fast_12 = {"cpu_count": 12, "load1": 0, "cpu_percent": 0, "build_speed": 2.5}
        self.assertEqual("machine-b", self.pick(slow_48, fast_12))
        self.assertEqual(
            "machine-a", self.pick({**slow_48, "build_speed": 2.5}, {**fast_12, "build_speed": 2.5})
        )

    def test_speed_counts_only_when_every_machine_reports_it(self) -> None:
        busy_48 = {"cpu_count": 48, "load1": 34, "cpu_percent": 70, "build_speed": 1.0}
        idle_12 = {"cpu_count": 12, "load1": 0, "cpu_percent": 0}
        self.assertEqual("machine-a", self.pick(busy_48, idle_12))
        self.assertEqual("machine-b", self.pick(busy_48, {**idle_12, "build_speed": 5.0}))

    def test_the_score_stays_between_zero_and_one_without_the_idle_bonus(self) -> None:
        fleet = Fleet(
            catalog(machine("machine-a"), machine("machine-b")),
            {"machine-a": sample(cpu_count=64), "machine-b": sample(cpu_count=8)},
            NOW,
        )
        choice = choose(WorkRequest("build"), fleet)
        scores = [choice.headroom, *(item.headroom for item in choice.alternatives)]
        self.assertTrue(all(score is not None and 0 <= score <= 1 for score in scores))
        self.assertGreater(scores[0] or 0, scores[1] or 0)

    def test_cpu_percent_without_load_still_ranks_and_accepts_a_machine(self) -> None:
        fleet = Fleet(
            catalog(machine("machine-a"), machine("machine-b")),
            {
                "machine-a": sample(load1=None, cpu_percent=80),
                "machine-b": sample(load1=None, cpu_percent=10),
            },
            NOW,
        )
        choice = choose(WorkRequest("build"), fleet)
        self.assertEqual(choice.machine_id, "machine-b")
        self.assertEqual([item.machine_id for item in choice.alternatives], ["machine-a"])

    def test_zero_build_speed_is_ignored_instead_of_crashing_or_zeroing_headroom(self) -> None:
        both_zero = Fleet(
            catalog(machine("machine-a"), machine("machine-b")),
            {
                "machine-a": sample(cpu_count=16, load1=8, cpu_percent=50, build_speed=0),
                "machine-b": sample(cpu_count=16, load1=0, cpu_percent=0, build_speed=0),
            },
            NOW,
        )
        self.assertEqual(choose(WorkRequest("build"), both_zero).machine_id, "machine-b")
        mixed = Fleet(
            catalog(machine("machine-a"), machine("machine-b")),
            {
                "machine-a": sample(cpu_count=16, load1=0, cpu_percent=0, build_speed=0),
                "machine-b": sample(cpu_count=16, load1=12, cpu_percent=75, build_speed=2.0),
            },
            NOW,
        )
        self.assertEqual(choose(WorkRequest("build"), mixed).machine_id, "machine-a")

    def test_equal_headroom_and_queue_prefers_more_cores_over_lower_id(self) -> None:
        fleet = Fleet(
            catalog(machine("machine-a"), machine("machine-b")),
            {
                "machine-a": sample(cpu_count=4, load1=0, cpu_percent=0),
                "machine-b": sample(cpu_count=16, load1=12, cpu_percent=75),
            },
            NOW,
        )
        self.assertEqual(choose(WorkRequest("build"), fleet).machine_id, "machine-b")


class ScaleTest(unittest.TestCase):
    def test_a_choice_stays_cheap_with_a_thousand_stored_reservations(self) -> None:
        names = [f"machine-{index:03d}" for index in range(100)]
        entries = [machine(name, cpu_slots=50) for name in names]
        samples = {name: sample() for name in names}
        with tempfile.TemporaryDirectory() as directory:
            router = MachineRouter(Path(directory), catalog(*entries), lambda: NOW)
            stored = [
                {
                    "id": f"r{index}",
                    "machine_id": names[index % 100],
                    "uses_gpu": False,
                    "slot": index // 100 + 1,
                    "work": "build",
                    "owner": "owner",
                    "pid": 100 + index,
                    "process_started_at": NOW,
                    "expires_at": NOW + 3600,
                }
                for index in range(1000)
            ]
            (Path(directory) / "reservations.json").write_text(json.dumps(stored), encoding="utf-8")
            started = time.process_time()
            for _ in range(100):
                self.assertIsNotNone(router.choose(WorkRequest("build"), samples).machine_id)
            self.assertLess(time.process_time() - started, 0.9)


class SharedStateTest(unittest.TestCase):
    def test_a_router_sees_a_reservation_another_process_took_after_it_last_looked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            catalog_a = catalog(machine("machine-a", cpu_slots=2))
            watcher = MachineRouter(Path(directory), catalog_a, lambda: NOW)
            other = MachineRouter(Path(directory), catalog_a, lambda: NOW)
            samples = {"machine-a": sample()}
            self.assertEqual([], watcher.reservations())
            self.assertIsNotNone(watcher.choose(WorkRequest("build"), samples).machine_id)
            for pid in (11, 12):
                request = ReservationRequest("machine-a", "build", "owner", pid, NOW, 600)
                self.assertIsNotNone(other.reserve(request))
            self.assertEqual(2, len(watcher.reservations()))
            self.assertIn(
                "no free slot", rejected(watcher.choose(WorkRequest("build"), samples))["machine-a"]
            )


class PolicyMistakeTest(unittest.TestCase):
    def test_a_machine_cannot_be_out_after_zero_failed_probes(self) -> None:
        with self.assertRaisesRegex(ConfigError, "probe_failures_to_exclude"):
            catalog(machine("machine-a"), probe_failures_to_exclude=0)


class EligibilityTest(unittest.TestCase):
    def reason(self, reading_now: Sample | None, request: WorkRequest | None = None, **entry: Any) -> str:
        samples = {} if reading_now is None else {"machine-a": reading_now}
        fleet = Fleet(catalog(machine("machine-a", **entry)), samples, NOW)
        return rejected(choose(request or WorkRequest("build"), fleet)).get("machine-a", "accepted")

    def test_missing_or_old_readings_never_count_as_free(self) -> None:
        nothing = {"load1": None, "cpu_percent": None}
        cases = {
            "no reading": None,
            "unreachable in the last reading": sample(reachable=False),
            "free memory not measured (minimum 6 GB)": sample(free_memory_gb=None),
            "free disk 3 GB is below the minimum 8 GB": sample(free_disk_gb=3),
            "load, CPU and slots not measured": sample(**nothing),
            "accepted": sample(cpu_percent=None, gpu_percent=None, free_gpu_memory_gb=None),
        }
        for reason, reading_now in cases.items():
            self.assertEqual(self.reason(reading_now), reason)
        self.assertIn("free memory not measured", self.reason(sample(free_memory_gb=float("inf"))))
        for measured_at in (NOW - 181, NOW + 181, None):
            self.assertEqual(self.reason(sample(measured_at=measured_at)), "reading expired")
        self.assertEqual(
            self.reason(sample(cpu_percent=None, load1=float("nan"))), "load, CPU and slots not measured"
        )

    def test_gpu_memory_limits_only_gpu_work(self) -> None:
        low = sample(free_gpu_memory_gb=1)
        self.assertEqual(self.reason(low), "accepted")
        self.assertIn("free GPU memory 1 GB", self.reason(low, WorkRequest("capture")))
        self.assertIn("minimum 30 GB", self.reason(sample(), WorkRequest("capture", free_gpu_memory_gb=30)))
        self.assertIn("minimum 90 GB", self.reason(sample(), WorkRequest("build", free_disk_gb=90)))

    def test_time_is_measured_only_on_the_reference_environment(self) -> None:
        other = {"environment": "linux-b"}
        difference = "environment linux-b differs from the reference linux-a"
        self.assertEqual(self.reason(sample(), WorkRequest("benchmark"), **other), difference)
        request = WorkRequest("build", reference_environment_only=True)
        self.assertEqual(self.reason(sample(), request, **other), difference)
        fleet = Fleet(catalog(machine("machine-a", **other)), {"machine-a": sample()}, NOW)
        self.assertEqual(choose(WorkRequest("build"), fleet).warnings, (difference,))

    def test_measuring_next_to_other_work_warns(self) -> None:
        fleet = Fleet(catalog(machine("machine-a")), {"machine-a": sample(cpu_slots_used=2)}, NOW)
        self.assertIn("noisy", choose(WorkRequest("benchmark"), fleet).warnings[0])
        self.assertEqual(choose(WorkRequest("build"), fleet).warnings, ())

    def test_urgent_slot_serves_only_urgent_requests(self) -> None:
        slots = {"gpu_slots": 6, "urgent_slots": 1}
        full = sample(gpu_slots_used=6)
        self.assertEqual(self.reason(full, WorkRequest("capture"), **slots), "no free slot (limit 6)")
        self.assertEqual(self.reason(full, WorkRequest("capture", urgent=True), **slots), "accepted")
        self.assertEqual(self.reason(full, WorkRequest("build"), **slots), "accepted")

    def test_pinned_request_never_moves_to_another_machine(self) -> None:
        machines = catalog(machine("machine-a"), machine("machine-b"))
        samples = {"machine-a": sample(), "machine-b": sample()}
        out = {"machine-a": Availability("out", NOW, "disk failing")}
        choice = choose(WorkRequest("build", pinned="machine-a"), Fleet(machines, samples, NOW, out))
        self.assertIsNone(choice.machine_id)
        self.assertEqual(choice.reason, "pinned machine machine-a cannot take it: marked out: disk failing")
        self.assertEqual(
            choose(WorkRequest("build"), Fleet(machines, samples, NOW, out)).machine_id, "machine-b"
        )
        with self.assertRaisesRegex(ConfigError, "machine-z"):
            choose(WorkRequest("build", pinned="machine-z"), Fleet(machines, samples, NOW))

    def test_disabled_machine_receives_nothing_even_when_pinned(self) -> None:
        request = WorkRequest("build", pinned="machine-a")
        self.assertEqual(self.reason(sample(), request, enabled=False), "disabled in the catalog")


class IdlenessTest(unittest.TestCase):
    def observe(self, minutes: list[int], **changes: Any) -> tuple[dict[str, Activity], Fleet]:
        """Track one reading per entry, each taken that many minutes ago."""
        activity: dict[str, Activity] = {}
        entry = machine("machine-a", paid=True, hourly_cost=0.8, currency="USD")
        for ago in minutes:
            moment = NOW - ago * 60
            fleet = Fleet(catalog(entry), {"machine-a": sample(measured_at=moment, **changes)}, moment)
            activity = track(activity, fleet)
        return activity, fleet

    def idle(self, minutes: list[int], queue: dict[str, int] | None = None, **changes: Any) -> IdleReport:
        activity, fleet = self.observe(minutes, **changes)
        return report(activity, fleet, queue)

    def test_idle_paid_machine_is_reported_with_cost_and_action(self) -> None:
        every_three = list(range(45, -1, -3))
        alert = self.idle(every_three, {"build": 2}).alerts[0]
        self.assertEqual((alert.idle_minutes, alert.estimated_cost, alert.currency), (45, 0.6, "USD"))
        self.assertEqual(alert.action, "reroute_work")
        self.assertEqual(self.idle(every_three, {"build": 0}).alerts[0].action, "consider_shutdown")
        self.assertEqual(self.idle(every_three, None).alerts[0].action, "reroute_work")
        self.assertEqual(self.idle(list(range(27, -1, -3))).alerts, ())

    def test_free_machine_standing_idle_is_not_reported(self) -> None:
        activity = {"machine-a": Activity(NOW, NOW - 7200, NOW - 7200)}
        fleet = Fleet(catalog(machine("machine-a")), {"machine-a": sample()}, NOW)
        self.assertEqual(report(activity, fleet, {}), IdleReport((), ()))

    def test_hole_in_the_readings_restarts_the_count(self) -> None:
        self.assertEqual(self.idle([60, 57, 54, 25, 22, 19, 16, 13, 10, 7, 4, 1, 0]).alerts, ())

    def test_busy_or_unreachable_moment_restarts_the_count(self) -> None:
        for interruption in ({"cpu_percent": 80}, {"reachable": False}):
            activity, _ = self.observe(list(range(45, 11, -3)))
            moment = NOW - 9 * 60
            machines = catalog(machine("machine-a", paid=True))
            broken = Fleet(machines, {"machine-a": sample(measured_at=moment, **interruption)}, moment)
            activity = track(activity, broken)
            for ago in (6, 3, 0):
                later = NOW - ago * 60
                activity = track(activity, Fleet(machines, {"machine-a": sample(measured_at=later)}, later))
            self.assertEqual(activity["machine-a"].measured_at, NOW)
            self.assertGreaterEqual(activity["machine-a"].idle_since or 0, NOW - 6 * 60)

    def test_machine_without_a_valid_reading_is_unknown_not_idle(self) -> None:
        activity, _ = self.observe(list(range(60, 3, -3)))
        old = {"machine-a": sample(measured_at=NOW - 240)}
        fleet = Fleet(catalog(machine("machine-a", paid=True)), old, NOW)
        self.assertEqual(report(track(activity, fleet), fleet, {}), IdleReport((), ("machine-a",)))

    def test_late_reading_does_not_undo_a_newer_one(self) -> None:
        activity, _ = self.observe([6, 3, 0])
        late = {"machine-a": sample(measured_at=NOW - 60, cpu_percent=90)}
        fleet = Fleet(catalog(machine("machine-a", paid=True)), late, NOW)
        self.assertEqual(track(activity, fleet), activity)

    def test_reading_dated_in_the_future_does_not_block_later_ones(self) -> None:
        machines = catalog(machine("machine-a", paid=True))
        activity = track({}, Fleet(machines, {"machine-a": sample(measured_at=NOW + 3600)}, NOW))
        self.assertEqual(activity, {})

    def test_idle_gpu_on_a_busy_machine_is_reported(self) -> None:
        alert = self.idle(list(range(60, -1, -3)), cpu_percent=90).alerts[0]
        self.assertEqual((alert.action, alert.idle_minutes), ("send_gpu_work", 60))

    def test_machine_missing_from_the_catalog_is_still_reported(self) -> None:
        activity = {"machine-z": Activity(NOW, NOW - 3600)}
        fleet = Fleet(catalog(), {"machine-z": sample()}, NOW)
        self.assertEqual([item.machine_id for item in report(activity, fleet, None).alerts], ["machine-z"])

    def test_queued_work_elsewhere_or_in_one_kind_reroutes_instead_of_shutting_down(self) -> None:
        machines = catalog(machine("machine-a", paid=True, work=["build", "test"]), machine("machine-b"))
        activity = {"machine-a": Activity(NOW, NOW - 3600)}
        backed_up = Fleet(machines, {"machine-a": sample(), "machine-b": sample(queue=2)}, NOW)
        self.assertEqual(report(activity, backed_up, {}).alerts[0].action, "reroute_work")
        quiet = Fleet(machines, {"machine-a": sample(), "machine-b": sample()}, NOW)
        self.assertEqual(report(activity, quiet, {"build": 2, "test": 0}).alerts[0].action, "reroute_work")

    def test_cpu_only_sample_without_gpu_reading_tracks_idle_without_gpu_idle(self) -> None:
        machines = catalog(machine("machine-a", paid=True, work=["build"]))
        fleet = Fleet(machines, {"machine-a": sample(gpu_percent=None)}, NOW)
        tracked = track({}, fleet)
        self.assertEqual(tracked["machine-a"], Activity(NOW, idle_since=NOW, gpu_idle_since=None))


class DiagnosisTest(unittest.TestCase):
    def health(self, fleet: Fleet) -> dict[str, MachineHealth]:
        return {item.machine_id: item for item in diagnose(fleet)}

    def test_preparation_is_a_warning_until_its_deadline(self) -> None:
        names = ("machine-a", "machine-b", "machine-c")
        availability = {
            "machine-a": Availability("preparing", NOW - 600),
            "machine-b": Availability("preparing", NOW - 2700),
        }
        machines = catalog(*(machine(name) for name in names))
        fleet = Fleet(machines, {name: sample() for name in names}, NOW, availability)
        choice = choose(WorkRequest("build"), fleet)
        self.assertEqual(choice.machine_id, "machine-c")
        self.assertEqual(rejected(choice), {"machine-a": "preparing", "machine-b": "preparation overdue"})
        health = self.health(fleet)
        self.assertEqual([health[name].status for name in names], ["warning", "failure", "ok"])

    def test_failures_and_limits_are_told_apart(self) -> None:
        machines = catalog(
            machine("machine-a", paid=True), machine("machine-b"), machine("machine-c", enabled=False)
        )
        samples = {
            "machine-a": sample(gpu_percent=None),
            "machine-b": sample(free_disk_gb=1),
            "machine-z": sample(),
        }
        health = self.health(Fleet(machines, samples, NOW))
        self.assertEqual(health["machine-a"].status, "warning")
        self.assertEqual(len(health["machine-a"].warnings), 2)
        self.assertEqual(health["machine-b"].failures, ("free disk 1 GB is below the minimum 8 GB",))
        self.assertIn("not in the catalog", health["machine-z"].warnings[0])
        self.assertNotIn("machine-c", health)

    def test_expired_reservations_are_listed_in_one_order_whatever_the_order_of_the_file(self) -> None:
        stored = [
            Reservation(f"r{i}", "machine-a", False, i, "build", f"owner-{i}", 10 + i, NOW, NOW - 10 * i)
            for i in range(1, 5)
        ]
        results = set()
        for seed in range(6):
            order = random.Random(seed).sample(stored, len(stored))
            fleet = Fleet(catalog(machine("machine-a")), {"machine-a": sample()}, NOW, reservations=order)
            results.add(diagnose(fleet)[0].warnings)
        self.assertEqual(1, len(results))

    def test_missing_reading_and_partial_cpu_readings_are_diagnosed_accurately(self) -> None:
        machines = catalog(
            machine("machine-a", work=["build"]),
            machine("machine-b", work=["build"], cpu_slots=2),
            machine("machine-c", work=["build"]),
        )
        samples = {
            "machine-b": sample(load1=None, cpu_percent=None),
            "machine-c": sample(load1=None, cpu_percent=15),
        }
        health = self.health(Fleet(machines, samples, NOW))
        self.assertEqual(
            (health["machine-a"].status, health["machine-a"].failures), ("failure", ("no reading",))
        )
        self.assertIn("load and CPU not measured: only slots decide", health["machine-b"].warnings)
        self.assertEqual(health["machine-c"].warnings, ())


class RouterTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = NOW

    def router(self, *machines: dict[str, Any]) -> MachineRouter:
        return MachineRouter(self.root, catalog(*(machines or (machine("machine-a"),))), lambda: self.now)

    def reservation(self, **changes: Any) -> ReservationRequest:
        values = {"machine_id": "machine-a", "work": "build", "owner": "task-1", "pid": 99}
        return ReservationRequest(**{**values, "process_started_at": NOW - 5, "seconds": 600, **changes})

    def test_requests_in_the_same_second_spread_over_machines(self) -> None:
        names = ("machine-a", "machine-b", "machine-c")
        machines = [machine(name, paid=True) for name in names]
        samples = {name: sample() for name in names}
        with ThreadPoolExecutor(6) as pool:
            requests = [
                pool.submit(self.router(*machines).choose, WorkRequest("build"), samples) for _ in range(6)
            ]
        chosen = [request.result().machine_id or "" for request in requests]
        self.assertEqual(sorted(chosen), sorted(names * 2))

    def test_reserved_slot_is_taken_until_it_expires(self) -> None:
        router = self.router(machine("machine-a", cpu_slots=1))
        first = router.reserve(self.reservation())
        assert first is not None
        self.assertIsNone(router.reserve(self.reservation(pid=100)))
        choice = router.choose(WorkRequest("build"), {"machine-a": sample()})
        self.assertEqual(rejected(choice), {"machine-a": "no free slot (limit 1)"})
        self.now += 600
        later = {"machine-a": sample(measured_at=self.now)}
        self.assertEqual(router.choose(WorkRequest("build"), later).machine_id, "machine-a")
        warning = router.diagnose(later)[0].warnings[0]
        self.assertIn("owner task-1, pid 99", warning)
        self.assertIsNotNone(router.reserve(self.reservation(pid=100)))
        self.assertIn(first, router.reservations())

    def test_released_slot_is_free_again(self) -> None:
        router = self.router(machine("machine-a", cpu_slots=1))
        taken = router.reserve(self.reservation())
        assert taken is not None
        self.assertEqual((router.release(taken.id), router.release(taken.id)), (True, False))
        self.assertIsNotNone(router.reserve(self.reservation()))

    def test_long_expired_reservations_are_forgotten(self) -> None:
        router = self.router()
        router.reserve(self.reservation())
        self.now += 600 + 72 * 3600 + 1
        router.reserve(self.reservation(owner="task-2"))
        self.assertEqual([item.owner for item in router.reservations()], ["task-2"])

    def test_cpu_gpu_and_urgent_slots_are_separate(self) -> None:
        router = self.router(machine("machine-a", cpu_slots=1, gpu_slots=1, urgent_slots=1))
        self.assertIsNotNone(router.reserve(self.reservation()))
        self.assertIsNotNone(router.reserve(self.reservation(work="capture")))
        self.assertIsNone(router.reserve(self.reservation(work="capture")))
        self.assertIsNotNone(router.reserve(self.reservation(work="capture", urgent=True)))

    def test_unusable_reservation_is_refused_before_it_is_stored(self) -> None:
        bad: list[dict[str, Any]] = [{"pid": -1}, {"pid": 0}, {"owner": ""}, {"seconds": 0}]
        for changes in [
            *bad,
            {"process_started_at": float("nan")},
            {"machine_id": "machine-z"},
            {"work": "x"},
        ]:
            with self.assertRaises(ConfigError):
                self.router().reserve(self.reservation(**changes))
        self.assertEqual(self.router().reservations(), [])

    def test_machine_is_out_only_after_repeated_probe_failures(self) -> None:
        samples = {"machine-a": sample()}

        def outcome() -> tuple[str, str]:
            # A new router each time: the count must live in the file, not in memory.
            choice = self.router().choose(WorkRequest("build"), samples)
            return rejected(choice).get("machine-a", "accepted"), self.router().diagnose(samples)[0].status

        self.router().record_probe("machine-a", succeeded=False)
        self.assertEqual(outcome(), ("last probe failed", "warning"))
        self.router().record_probe("machine-a", succeeded=False)
        self.assertEqual(outcome(), ("out after 2 failed probes in a row", "failure"))
        self.router().record_probe("machine-a", succeeded=True)
        self.assertEqual(outcome(), ("accepted", "ok"))

    def test_single_probe_failure_stops_mattering_when_it_is_old(self) -> None:
        self.router().record_probe("machine-a", succeeded=False)
        self.now += 181
        choice = self.router().choose(WorkRequest("build"), {"machine-a": sample(measured_at=self.now)})
        self.assertEqual(choice.machine_id, "machine-a")

    def test_repeating_preparing_does_not_extend_the_deadline(self) -> None:
        self.router().set_state("machine-a", "preparing")
        self.now += 1700
        self.assertEqual(self.router().set_state("machine-a", "preparing").since, NOW)
        self.assertEqual(self.router().set_state("machine-a", "ready").since, self.now)
        with self.assertRaises(ConfigError):
            self.router().set_state("machine-z", "ready")

    def test_idle_count_survives_a_restart(self) -> None:
        paid = machine("machine-a", paid=True)
        for _ in range(11):
            samples = {"machine-a": sample(measured_at=self.now)}
            self.router(paid).record_samples(samples)
            self.now += 180
        idle = self.router(paid).idle_report({"machine-a": sample(measured_at=self.now)})
        self.assertEqual(idle.alerts[0].idle_minutes, 33)
        with self.assertRaisesRegex(ConfigError, "unknown work"):
            self.router(paid).idle_report({}, {"typo": 1})

    def test_corrupt_state_is_reported_and_left_untouched(self) -> None:
        for name in ("reservations", "choices", "availability"):
            wrong_shape = "{}" if name != "availability" else "[]"
            for content in (
                '{"a": [1, ',
                '"text"',
                wrong_shape,
                '[{"a": 1}]' if name != "availability" else '{"a": 1}',
            ):
                path = self.root / f"{name}.json"
                path.write_text(content)
                with self.assertRaisesRegex(StateError, name):
                    self.router().choose(WorkRequest("build"), {"machine-a": sample()})
                self.assertEqual(path.read_text(), content)
                path.unlink()


class SettingsTest(unittest.TestCase):
    def test_policy_and_minimums_merge_key_by_key(self) -> None:
        entry = machine("machine-a", minimum_free={"memory_gb": None})
        loaded = catalog(entry, minimum_free={"disk_gb": 40}, idle_window_minutes=10)
        minimum = loaded.machines["machine-a"].minimum_free
        self.assertEqual((minimum.disk_gb, minimum.memory_gb, minimum.gpu_memory_gb), (40, None, 3))
        self.assertEqual((loaded.policy.idle_window_minutes, loaded.policy.max_sample_age_seconds), (10, 180))

    def test_defaults_alone_are_valid_and_list_no_machine(self) -> None:
        loaded = parse_catalog({}, "test")
        choice = choose(WorkRequest("build"), Fleet(loaded, {}, NOW))
        self.assertEqual(choice.reason, "the catalog has no machine")

    def test_mistakes_are_refused_with_their_place(self) -> None:
        mistakes: dict[str, dict[str, Any]] = {
            "unknown key hosts": machine("machine-a", hosts="x"),
            "unknown work bake": machine("machine-a", work=["bake"]),
            "gpu_host": machine("machine-a", gpu_host=None),
            "max_jobs and memory": machine("machine-a", max_jobs=0),
            "missing host": {"id": "machine-a"},
            "expected a whole number": machine("machine-a", cpu_slots=-1),
            "expected bool": machine("machine-a", enabled="no"),
        }
        for message, entry in mistakes.items():
            with self.assertRaisesRegex(ConfigError, f"machine-a.*{message}"):
                catalog(entry)
        with self.assertRaisesRegex(ConfigError, "appears twice"):
            catalog(machine("machine-a"), machine("machine-a"))
        with self.assertRaisesRegex(ConfigError, "reference_environment"):
            catalog(machine("machine-a"), reference_environment=None)
        with self.assertRaisesRegex(ConfigError, "unknown section machine"):
            parse_catalog({"machine": []}, "test")
        self.assertEqual(
            catalog(machine("machine-a"), probe_failures_to_exclude=1).policy.probe_failures_to_exclude, 1
        )
        with self.assertRaisesRegex(ConfigError, "probe_failures_to_exclude"):
            catalog(machine("machine-a"), probe_failures_to_exclude=0)
        with self.assertRaisesRegex(ConfigError, "expected str"):
            catalog(machine("machine-a", host=["not-a-string"]))


class CommandTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        config = {
            "machines": [machine("machine-a", work=["build"], cpu_slots=1)],
            # The command reads the real clock, so accept readings of any age.
            "policy": {"max_sample_age_seconds": 1e12},
        }
        (self.root / "machines.yaml").write_text(json.dumps(config))
        (self.root / "samples.json").write_text(json.dumps({"machines": {"machine-a": reading()}}))

    def run_command(self, *arguments: str) -> tuple[int, dict[str, Any]]:
        output, errors = io.StringIO(), io.StringIO()
        base = ["--config", str(self.root / "machines.yaml"), "--root", str(self.root)]
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main([*base, *arguments])
        return code, json.loads(output.getvalue() or "{}") | {"stderr": errors.getvalue()}

    def test_exit_code_tells_yes_no_and_error_apart(self) -> None:
        code, answer = self.run_command("choose", "build")
        self.assertEqual((code, answer["machine_id"], answer["jobs"]), (0, "machine-a", 15))
        self.run_command("set-state", "machine-a", "out", "--reason", "repair")
        code, answer = self.run_command("choose", "build")
        self.assertEqual((code, answer["rejected"][0]["reason"]), (1, "marked out: repair"))
        self.assertEqual(self.run_command("diagnose")[0], 1)
        code, answer = self.run_command("choose", "bake")
        self.assertEqual(code, 2)
        self.assertIn("unknown work", answer["stderr"])

    def test_reserve_and_release_round_trip(self) -> None:
        reserve = (
            "reserve",
            "machine-a",
            "build",
            "--owner",
            "task-1",
            "--pid",
            "7",
            "--process-started-at",
            "1",
        )
        code, taken = self.run_command(*reserve)
        self.assertEqual((code, self.run_command(*reserve)[0]), (0, 1))
        self.assertTrue(self.run_command("release", taken["id"])[1]["released"])
        self.assertEqual(self.run_command(*reserve)[0], 0)

    def test_readings_feed_the_idle_report(self) -> None:
        code, recorded = self.run_command("record-samples")
        self.assertEqual((code, list(recorded["machines"])), (0, ["machine-a"]))
        self.assertEqual(self.run_command("idle", "--queued", "build=2")[1]["alerts"], [])

    def test_missing_samples_file_is_an_error_not_an_empty_fleet(self) -> None:
        (self.root / "samples.json").unlink()
        self.assertEqual(self.run_command("choose", "build")[0], 2)
        (self.root / "samples.json").write_text("[]")
        with self.assertRaises(StateError):
            load_samples(self.root / "samples.json")

    def test_record_probe_cli_excludes_on_failed_and_restores_on_ok(self) -> None:
        self.assertEqual(self.run_command("record-probe", "machine-a", "failed")[0], 0)
        code, answer = self.run_command("choose", "build")
        self.assertEqual((code, answer["rejected"][0]["reason"]), (1, "last probe failed"))
        self.assertEqual(self.run_command("record-probe", "machine-a", "ok")[0], 0)
        self.assertEqual(self.run_command("choose", "build")[0], 0)

    def test_diagnose_cli_exits_one_when_any_machine_fails_alongside_healthy_ones(self) -> None:
        config = {
            "machines": [
                machine("machine-a", work=["build"]),
                machine("machine-b", work=["build"]),
            ],
            "policy": {"max_sample_age_seconds": 1e12},
        }
        (self.root / "machines.yaml").write_text(json.dumps(config))
        (self.root / "samples.json").write_text(
            json.dumps({"machines": {"machine-a": reading(), "machine-b": reading()}})
        )
        self.run_command("set-state", "machine-b", "out", "--reason", "broken")
        code, answer = self.run_command("diagnose")
        self.assertEqual((code, answer["ok"]), (1, False))


class ReviewDefectsTest(unittest.TestCase):
    def test_non_urgent_reserve_respects_slot_limit_while_urgent_slot_is_held(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            router = MachineRouter(
                Path(directory), catalog(machine("machine-a", cpu_slots=1, urgent_slots=1)), lambda: NOW
            )
            regular = router.reserve(ReservationRequest("machine-a", "build", "t1", 10, NOW))
            urgent = router.reserve(ReservationRequest("machine-a", "build", "t2", 11, NOW, urgent=True))
            assert regular is not None and urgent is not None
            self.assertTrue(router.release(regular.id))
            self.assertIsNone(router.reserve(ReservationRequest("machine-a", "build", "t3", 12, NOW)))

    def test_clock_going_backwards_does_not_mark_a_busy_paid_machine_for_shutdown(self) -> None:
        paid = catalog(machine("machine-a", paid=True, hourly_cost=1.0))
        activity: dict[str, Activity] = {}
        for minute in range(0, 36, 3):
            moment = NOW + minute * 60
            activity = track(activity, Fleet(paid, {"machine-a": sample(measured_at=moment)}, moment))
        # Clock jumps back 10 minutes while the machine is now busy at 95% CPU.
        stepped_back = NOW + 23 * 60
        busy_fleet = Fleet(
            paid, {"machine-a": sample(measured_at=stepped_back, cpu_percent=95)}, stepped_back
        )
        activity = track(activity, busy_fleet)
        self.assertEqual(report(activity, busy_fleet, {"build": 0}).alerts, ())

    def test_huge_integer_in_one_sample_does_not_crash_fleet_loading(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "samples.json"
            path.write_text(
                json.dumps(
                    {"machines": {"machine-a": {**reading(), "load1": 10**400}, "machine-b": reading()}}
                ),
                encoding="utf-8",
            )
            samples = load_samples(path)
            self.assertIsNone(samples["machine-a"].load1)
            self.assertEqual(samples["machine-b"].load1, 1)


if __name__ == "__main__":
    unittest.main()

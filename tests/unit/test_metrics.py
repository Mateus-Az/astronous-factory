import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.observability import metrics
from astronous.observability.metrics import (
    ForecastQuery,
    Selection,
    build_summary,
    load_records,
    load_settings,
)
from astronous.observability.metrics.outliers import stuck_items
from astronous.observability.metrics.records import select

NOW = 1_800_000_000.0
MINUTE = 60.0
SETTINGS = replace(
    load_settings(),
    items_glob="items/*.json",
    batches_glob="batches/*.json",
    stages=("queue", "build", "gate", "review", "ready", "integrate", "approval", "rework", "blocked"),
    done_stage="merged",
    waiting_stages=("queue", "ready", "approval"),
    rework_stages=("rework", "blocked"),
    return_outcomes=("queue", "rework"),
    batch_timings=("build", "test", "wait", "capture"),
)
"""Another factory than the packaged flow: the names of stages are free text."""


def at(minutes_ago: float) -> float:
    return NOW - minutes_ago * MINUTE


def stay(stage: str, began: float, ended: float, outcome: str | None = None) -> dict[str, Any]:
    """A stay between two moments given in minutes before NOW."""
    return {"stage": stage, "start": at(began), "end": at(ended), "outcome": outcome}


class Workspace(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.root = Path(self._directory.name)

    def add_item(
        self, name: str, history: list[dict[str, Any]], stage: str = "merged", **fields: Any
    ) -> None:
        since = fields.pop("since", history[-1]["end"] if history else None)
        record = {"id": name, "stage": stage, "since": since, "history": history, **fields}
        self.write(f"items/{name}.json", json.dumps(record))

    def add_quick(self, name: str, minutes: float, ended_ago: float = 0, **fields: Any) -> None:
        """An item that builds for half the time, passes the gate for the rest and finishes."""
        half = minutes / 2
        history = [
            stay("build", ended_ago + minutes, ended_ago + half, "gate"),
            stay("gate", ended_ago + half, ended_ago, "merged"),
        ]
        self.add_item(name, history, **fields)

    def add_batch(self, name: str, **fields: Any) -> None:
        """`items` and `rejected` are ids; the rest is written as `merge_train` does."""
        branches, ejections = (
            [{"id": item} for item in fields.pop(key, [])] for key in ("items", "rejected")
        )
        record = {**fields, "branches": branches, "ejections": ejections}
        self.write(f"batches/{name}.json", json.dumps(record))

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def records(self, selection: Selection | None = None) -> metrics.Records:
        return select(load_records(self.root, SETTINGS), selection or Selection())

    def summary(self, window_hours: float | None = None) -> dict[str, Any]:
        return build_summary(self.records(), SETTINGS, NOW, window_hours)

    def forecast(self, **query: Any) -> dict[str, Any]:
        return metrics.forecast(self.records().items, SETTINGS, NOW, ForecastQuery(**query), random.Random(0))


class EmptyDataTest(Workspace):
    def test_empty_directory_reports_no_data_and_no_bottleneck(self) -> None:
        summary = self.summary()
        self.assertEqual(summary["cycle_minutes"], {"n": 0, "no_data": True})
        self.assertIsNone(summary["bottleneck"])
        self.assertEqual(summary["by_stage"], {})

    def test_forecast_without_samples_gives_no_numbers(self) -> None:
        result = self.forecast(stage="build")
        self.assertEqual(result["confidence"], "no_data")
        self.assertEqual([result["p25_minutes"], result["p50_minutes"], result["p85_minutes"]], [None] * 3)


class CycleBreakdownTest(Workspace):
    def setUp(self) -> None:
        super().setUp()
        for number in range(6):
            history = [
                stay("build", 45, 15, "gate"),
                stay("gate", 15, 5, "ready"),
                stay("ready", 5, 0, "merged"),
            ]
            self.add_item(f"quick-{number}", history)
        for number in range(2):
            history = [
                stay("build", 160, 120, "gate"),
                stay("gate", 120, 100, "rework"),
                stay("rework", 100, 50, "build"),
                stay("build", 50, 30, "gate"),
                stay("gate", 30, 20, "ready"),
                stay("ready", 20, 0, "merged"),
            ]
            self.add_item(f"slow-{number}", history, round=2)

    def test_cycle_percentiles_include_the_slow_tail(self) -> None:
        cycle = self.summary()["cycle_minutes"]
        self.assertEqual((cycle["n"], cycle["p50"], cycle["p75"]), (8, 45.0, 73.8))

    def test_time_split_separates_first_round_waiting_and_rework_and_adds_to_100(self) -> None:
        split = self.summary()["time_split_pct"]
        self.assertEqual(split, {"work_first_round": 61.0, "waiting": 5.1, "rework": 33.9})
        self.assertEqual(round(sum(split.values()), 1), 100.0)

    def test_slow_items_are_listed_as_outliers(self) -> None:
        outliers = self.summary()["outliers"]
        self.assertEqual([entry["id"] for entry in outliers], ["slow-0", "slow-1"])

    def test_stage_table_counts_every_stay(self) -> None:
        table = self.summary()["by_stage"]
        self.assertEqual(table["build"]["n"], 10)
        self.assertEqual(table["rework"]["total_minutes"], 100.0)

    def test_window_leaves_out_cycles_that_ended_before_it(self) -> None:
        self.add_quick("old", 40, ended_ago=600)
        self.assertEqual(self.summary()["cycle_minutes"]["n"], 9)
        windowed = self.summary(window_hours=5)
        self.assertEqual(windowed["cycle_minutes"]["n"], 8)
        self.assertEqual(windowed["by_stage"]["build"]["n"], 10)

    def test_outliers_list_the_worst_items_first(self) -> None:
        for index, minutes in enumerate((90, 200, 150, 300, 120, 250)):
            self.add_quick(f"extra-{index}", minutes)
        slow = [entry for entry in self.summary()["outliers"] if entry["kind"] == "cycle"]
        self.assertEqual([entry["id"] for entry in slow], ["extra-3", "extra-5", "extra-1"])


class OverlapTest(Workspace):
    def test_batch_timings_describe_the_integration_stage_and_do_not_add_to_the_cycle(self) -> None:
        history = [stay("build", 40, 20, "integrate"), stay("integrate", 20, 0, "merged")]
        self.add_item("a", history, delivered_at=at(20))
        timings = {"build": 300, "test": 600, "wait": 120, "capture": 180}
        self.add_batch("one", state="landed", updated_at=at(0), items=["a"], seconds=timings)
        summary = self.summary()
        self.assertEqual(summary["cycle_minutes"]["p50"], 40.0)
        self.assertEqual(
            summary["batches"]["timing_p50_minutes"],
            {"build": 5.0, "test": 10.0, "wait": 2.0, "capture": 3.0},
        )

    def test_wait_for_integration_counts_only_batches_that_confirm_it(self) -> None:
        self.add_quick("a", 20, delivered_at=at(30))
        self.add_quick("b", 20, delivered_at=at(90))
        self.add_batch("done", state="landed", updated_at=at(0), items=["a"])
        self.add_batch("failed", state="failed", updated_at=at(0), items=["b"])
        wait = self.summary()["integration_wait_minutes"]
        self.assertEqual((wait["n"], wait["p50"]), (1, 30.0))


class DenominatorTest(Workspace):
    def test_returned_and_stuck_items_stay_in_the_rates(self) -> None:
        for number in range(3):
            self.add_quick(f"clean-{number}", 30)
        self.add_item("returned", [stay("gate", 50, 30, "rework")], stage="rework", since=at(30))
        self.add_item("blocked", [stay("build", 90, 60, "blocked")], stage="blocked", since=at(60))
        self.add_item(
            "reworked-done",
            [stay("build", 80, 60, "gate"), stay("rework", 60, 40, "build"), stay("build", 40, 0, "merged")],
            stage="merged",
            round=1,
        )
        quality = self.summary()["quality"]
        self.assertEqual(quality["first_pass_pct"], 50.0)
        self.assertEqual(quality["rework_pct"], 50.0)

    def test_item_past_its_first_round_counts_as_rework_even_without_a_recorded_return(self) -> None:
        self.add_quick("clean", 30)
        self.add_quick("second-round", 30, round=2)
        self.assertEqual(self.summary()["quality"]["rework_pct"], 50.0)
        self.assertEqual(self.summary()["quality"]["mean_rounds"], 1.5)

    def test_rehearsal_items_and_batches_are_ignored_unless_requested(self) -> None:
        self.add_quick("real", 30)
        self.add_quick("practice", 30, rehearsal=True)
        self.add_batch("practice", state="landed", updated_at=at(0), items=["practice"], rehearsal=True)
        self.assertEqual(len(self.records().items), 1)
        self.assertEqual(len(self.records().batches), 0)
        everything = self.records(Selection(include_rehearsal=True))
        self.assertEqual((len(everything.items), len(everything.batches)), (2, 1))

    def test_build_cost_counts_retries_but_divides_by_delivered_items_only(self) -> None:
        self.add_quick("a", 40)
        self.add_quick("b", 40)
        self.add_item("failed", [stay("build", 90, 30, "blocked")], stage="blocked", since=at(30))
        self.assertEqual(self.summary()["quality"]["build_minutes_per_delivery"], 50.0)

    def test_batch_rejections_enter_the_rate(self) -> None:
        self.add_batch("one", state="landed", updated_at=at(0), items=["a", "b", "c"], rejected=["d"])
        self.assertEqual(self.summary()["quality"]["rejected_from_batch_pct"], 25.0)


class BottleneckTest(Workspace):
    def test_items_still_waiting_count_even_when_nothing_finished_there(self) -> None:
        for number in range(4):
            self.add_item(
                f"held-{number}", [stay("review", 60, 50, "approval")], stage="approval", since=at(50)
            )
        bottleneck = self.summary()["bottleneck"]
        self.assertEqual(bottleneck["stage"], "approval")
        self.assertEqual((bottleneck["items_held"], bottleneck["accumulated_wait_minutes"]), (4, 200.0))
        self.assertTrue(bottleneck["no_baseline"])

    def test_stage_beyond_its_usual_duration_outranks_a_busier_normal_one(self) -> None:
        for number in range(6):
            self.add_item(
                f"past-{number}", [stay("review", 400, 390, "ready"), stay("gate", 395, 385, "ready")]
            )
        self.add_item("slow", [stay("review", 100, 90, "ready")], stage="review", since=at(90))
        self.add_item("normal", [stay("gate", 20, 10, "ready")], stage="gate", since=at(10))
        ranking = self.summary()["bottleneck_ranking"]
        self.assertEqual([row["stage"] for row in ranking], ["review", "gate"])
        self.assertEqual(ranking[1]["index"], 0.0)

    def test_recent_slowdown_raises_the_index(self) -> None:
        steady = [stay("gate", 1000 + i, 990 + i, "ready") for i in range(6)]
        slower = [stay("gate", 30 + i, 10 + i, "ready") for i in range(6)]
        self.add_item("history", steady + slower)
        self.add_item("open", [], stage="gate", since=at(60))
        row = self.summary()["bottleneck"]
        self.assertIn("recent p75", row["reason"])

    def test_nothing_beyond_normal_means_no_bottleneck(self) -> None:
        for number in range(6):
            self.add_item(f"past-{number}", [stay("gate", 400, 300, "ready")])
        self.add_item("fine", [], stage="gate", since=at(20))
        self.assertIsNone(self.summary()["bottleneck"])

    def test_open_item_far_beyond_p90_is_listed_as_stuck(self) -> None:
        for number in range(6):
            self.add_item(f"past-{number}", [stay("gate", 400, 390, "ready")])
        self.add_item("stuck-short", [], stage="gate", since=at(60))
        self.add_item("stuck-long", [], stage="gate", since=at(120))
        summary = self.summary()
        stuck = [entry for entry in summary["outliers"] if entry["kind"] == "stuck"]
        self.assertEqual(
            [(entry["id"], entry["minutes"]) for entry in stuck], [("stuck-long", 120), ("stuck-short", 60)]
        )
        self.assertEqual(summary["by_stage"]["gate"]["oldest_open_minutes"], 120.0)


class ForecastTest(Workspace):
    def add_cases(self, count: int, risk: str = "low") -> None:
        for number in range(count):
            history = [
                stay("build", 100 + number, 60, "gate"),
                stay("gate", 60, 30 - number, "ready"),
                stay("ready", 30 - number, 0, "merged"),
            ]
            self.add_item(f"{risk}-{number}", history, labels={"risk": risk})

    def test_interval_is_ordered_and_confidence_follows_the_sample_size(self) -> None:
        self.add_cases(3)
        few = self.forecast(stage="gate")
        self.assertLessEqual(few["p25_minutes"], few["p50_minutes"])
        self.assertLessEqual(few["p50_minutes"], few["p85_minutes"])
        self.assertEqual((few["samples"], few["confidence"]), (3, "low"))
        self.add_cases(12, risk="mid")
        self.assertEqual(self.forecast(stage="gate")["confidence"], "high")

    def test_forecast_counts_only_the_stages_still_ahead(self) -> None:
        self.add_cases(6)
        ahead = self.forecast(stage="gate")["p50_minutes"]
        everything = self.forecast(stage="build")["p50_minutes"]
        self.assertLess(ahead, everything)

    def test_few_cases_with_the_same_label_fall_back_to_all_cases(self) -> None:
        self.add_cases(6)
        self.add_cases(2, risk="high")
        result = self.forecast(stage="gate", label_value="high")
        self.assertEqual(result["samples"], 8)
        self.assertIn("used all of them", result["note"])

    def test_item_forecast_discounts_the_time_already_spent_in_the_stage(self) -> None:
        self.add_cases(8)
        self.add_item("now", [], stage="gate", since=at(10))
        fresh = self.forecast(stage="gate")["p50_minutes"]
        waiting = self.forecast(item_id="now")
        self.assertEqual(waiting["p50_minutes"], fresh - 10)
        self.assertIn("already spent", waiting["note"])
        self.add_item("overdue", [], stage="gate", since=at(500))
        self.assertIn("likely an underestimate", self.forecast(item_id="overdue")["note"])

    def test_item_forecast_uses_item_label_and_first_entry_across_rework(self) -> None:
        for number in range(6):
            self.add_quick(f"fast-{number}", 20, labels={"risk": "low"})
            history = [
                stay("build", 120, 100, "rework"),
                stay("rework", 100, 20, "build"),
                stay("build", 20, 0, "merged"),
            ]
            self.add_item(f"rework-{number}", history, labels={"risk": "high"})
        self.add_item("open-high", [], stage="build", since=at(0), labels={"risk": "high"})
        self.assertEqual(self.forecast(item_id="open-high")["p50_minutes"], 120)

    def test_item_that_is_done_needs_no_forecast_and_unknown_item_has_no_numbers(self) -> None:
        self.add_cases(1)
        self.assertEqual(self.forecast(item_id="low-0")["p50_minutes"], 0)
        self.assertIsNone(self.forecast(item_id="missing")["p50_minutes"])

    def test_queue_forecast_repeats_and_grows_with_the_queue(self) -> None:
        self.assertEqual(self.forecast(queue_size=4, slots=2)["confidence"], "no_data")
        for number in range(6):
            self.add_quick(f"fast-{number}", 20, labels={"risk": "low"})
            self.add_quick(f"slow-{number}", 100, labels={"risk": "high"})
        small = self.forecast(queue_size=3, slots=2, label_value="high")
        self.assertEqual(small, self.forecast(queue_size=3, slots=2, label_value="high"))
        self.assertEqual(small["p50_minutes"], 200)
        self.assertEqual(self.forecast(queue_size=3, slots=2, label_value="low")["p50_minutes"], 40)
        self.assertGreater(
            self.forecast(queue_size=6, slots=2, label_value="high")["p50_minutes"], small["p50_minutes"]
        )
        for number in range(3):
            self.add_item(f"active-{number}", [], stage="build", since=at(5))
        inferred = self.forecast(queue_size=3, label_value="high")
        self.assertEqual(inferred["p50_minutes"], 100)

    def test_query_must_ask_for_exactly_one_thing(self) -> None:
        with self.assertRaises(metrics.MetricsError):
            ForecastQuery()
        with self.assertRaises(metrics.MetricsError):
            ForecastQuery(item_id="a", stage="gate")


class CompareTest(Workspace):
    def finished(self) -> list[tuple[metrics.Item, metrics.Cycle]]:
        items = self.records().items
        return [(i, c) for i in items if (c := metrics.timeline.finished_cycle(i, SETTINGS))]

    def fill(self, before: int, after: int) -> None:
        for number in range(before):
            self.add_quick(f"old-{number}", 80 + number, ended_ago=1000 + number)
        for number in range(after):
            self.add_quick(f"new-{number}", 40 + number, ended_ago=number)

    def test_clear_improvement_with_enough_samples_is_reported(self) -> None:
        for number in range(8):
            self.add_quick(f"old-{number}", 80 + number, ended_ago=1000 + 60 * number)
            self.add_quick(f"new-{number}", 40 + number, ended_ago=30 * number)
        result = metrics.compare(self.finished(), SETTINGS, at(500))
        self.assertEqual(result["verdict"], "improved")
        self.assertFalse(result["insufficient_sample"])
        self.assertLess(result["deltas"]["p50_minutes"], 0)
        self.assertEqual(result["before"]["throughput_per_hour"], round(8 / 7, 2))
        self.assertEqual(result["after"]["throughput_per_hour"], round(8 / 3.5, 2))

    def test_small_sides_are_inconclusive(self) -> None:
        self.fill(8, 3)
        result = metrics.compare(self.finished(), SETTINGS, at(500))
        self.assertEqual(result["verdict"], "inconclusive")
        self.assertFalse(result["insufficient_sample"])

    def test_a_side_with_two_items_has_no_deltas(self) -> None:
        self.fill(8, 2)
        result = metrics.compare(self.finished(), SETTINGS, at(500))
        self.assertTrue(result["insufficient_sample"])
        self.assertIsNone(result["deltas"]["p50_minutes"])

    def test_difference_inside_the_noise_is_inconclusive(self) -> None:
        for number in range(8):
            self.add_quick(f"old-{number}", 40 + 10 * number, ended_ago=1000 + number)
            self.add_quick(f"new-{number}", 42 + 10 * number, ended_ago=number)
        self.assertEqual(metrics.compare(self.finished(), SETTINGS, at(500))["verdict"], "inconclusive")


class DirtyDataTest(Workspace):
    def test_bad_files_and_entries_are_reported_and_never_stop_the_run(self) -> None:
        self.add_quick("good", 40)
        self.write("items/cut.json", '{"id": "cut", "history": [')
        self.write("items/no-id.json", '{"stage": "gate"}')
        inverted = [
            stay("build", 10, 20),
            stay("gate", 0, 0, "merged"),
            {"stage": "gate", "start": "x", "end": 1},
        ]
        self.add_item("clock", inverted)
        records = self.records()
        self.assertEqual(len(records.items), 2)
        self.assertEqual(records.discarded, 2)
        self.assertEqual(len(records.warnings), 2)
        self.assertTrue(any("cut.json" in warning for warning in records.warnings))

    def test_repeated_stay_is_counted_once(self) -> None:
        stays = [stay("build", 30, 20, "gate"), stay("build", 30, 20, "gate"), stay("gate", 20, 0, "merged")]
        self.add_item("twice", stays)
        self.assertEqual(self.summary()["by_stage"]["build"]["n"], 1)

    def test_item_without_history_is_counted_apart_and_not_assigned_to_a_stage(self) -> None:
        self.add_item("bare", [], stage="gate", since=None)
        summary = self.summary()
        self.assertEqual(summary["incomplete"], 1)
        self.assertEqual(summary["by_stage"], {})

    def test_small_sample_is_marked_and_shows_raw_values(self) -> None:
        for number in range(3):
            self.add_quick(f"a-{number}", 30 + number)
        cycle = self.summary()["cycle_minutes"]
        self.assertTrue(cycle["small_sample"])
        self.assertEqual(cycle["raw"], [30.0, 31.0, 32.0])


class HostileDataTest(Workspace):
    def test_file_nested_too_deep_is_a_warning_and_never_stops_the_run(self) -> None:
        self.write("items/deep.json", "[" * 200_000)
        self.add_quick("fine", 30)
        records = self.records()
        self.assertEqual(len(records.items), 1)
        self.assertEqual(len(records.warnings), 1)

    def test_same_stays_in_another_order_give_the_same_item(self) -> None:
        stays = [
            stay("rework", 100, 100, "build"),
            stay("build", 100, 50, "gate"),
            stay("gate", 50, 0, "merged"),
        ]
        self.add_item("forward", stays)
        self.add_item("backward", list(reversed(stays)))
        by_id = {item.id: item for item in self.records().items}
        self.assertEqual(by_id["forward"].transitions, by_id["backward"].transitions)

    def test_stays_that_repeat_a_start_keep_the_same_one_in_any_order(self) -> None:
        first, second = stay("build", 100, 80, "gate"), stay("build", 100, 60, "gate")
        self.add_item("forward", [first, second])
        self.add_item("backward", [second, first])
        by_id = {item.id: item for item in self.records().items}
        self.assertEqual(by_id["forward"].transitions, by_id["backward"].transitions)

    def test_time_split_never_shows_a_negative_share(self) -> None:
        for number in range(2):
            self.add_item(
                f"item-{number}", [stay("build", 20000, 13330, "ready"), stay("queue", 13330, 0, "merged")]
            )
        split = self.summary()["time_split_pct"]
        self.assertGreaterEqual(min(split.values()), 0)
        self.assertEqual(round(sum(split.values()), 1), 100.0)

    def test_stuck_items_sort_each_stage_history_once(self) -> None:
        sorted_calls = []

        class Counting(list[float]):
            def __iter__(self) -> Any:
                sorted_calls.append(1)
                return super().__iter__()

        items = [metrics.Item(f"i{n}", "gate", at(500), 1, {}, False, None, ()) for n in range(20)]
        history = {"gate": Counting([float(n) for n in range(10)])}
        stuck_items(items, history, NOW, 5)
        self.assertEqual(len(sorted_calls), 1)

    def test_window_must_be_a_positive_number_of_hours(self) -> None:
        for window in (float("nan"), float("inf"), -3.0):
            with self.subTest(window=window), self.assertRaises(metrics.MetricsError):
                build_summary(self.records(), SETTINGS, NOW, window)

    def test_slots_must_be_at_least_one(self) -> None:
        for slots in (0, -1):
            with self.subTest(slots=slots), self.assertRaises(metrics.MetricsError):
                ForecastQuery(queue_size=3, slots=slots)


class SettingsTest(Workspace):
    def load(self, text: str) -> metrics.Settings:
        self.write("metrics.yaml", text)
        return load_settings(self.root / "metrics.yaml")

    def test_unknown_key_is_refused_with_the_valid_ones(self) -> None:
        with self.assertRaisesRegex(ConfigError, "unknown key.*valid keys"):
            self.load("sprint_length: 3\n")

    def test_done_stage_cannot_also_be_a_stage(self) -> None:
        with self.assertRaisesRegex(ConfigError, "done_stage"):
            self.load("done_stage: gate\n")

    def test_waiting_stage_must_exist(self) -> None:
        with self.assertRaisesRegex(ConfigError, "unknown stage"):
            self.load("waiting_stages: [lounge]\n")

    def test_forecast_percentiles_must_ascend(self) -> None:
        with self.assertRaisesRegex(ConfigError, "ascending"):
            self.load("forecast_percentiles: [90, 50, 10]\n")

    def test_invalid_setting_types_and_start_stage_are_refused(self) -> None:
        for bad in (
            "start_stage: nonexistent\n",
            "recent_hours: 0\n",
            "min_samples: 0\n",
            "min_samples: true\n",
            "stages: not-a-list\n",
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.load(bad)

    def test_other_stage_names_work_without_code_changes(self) -> None:
        custom = self.load(
            "stages: [todo, doing, check]\nstart_stage: doing\ndone_stage: shipped\n"
            "waiting_stages: [todo]\nrework_stages: []\nreturn_outcomes: [todo]\nitems_glob: 'items/*.json'\n"
        )
        record = {
            "id": "x",
            "stage": "shipped",
            "since": at(0),
            "history": [stay("doing", 30, 10, "check"), stay("check", 10, 0, "shipped")],
        }
        self.write("items/x.json", json.dumps(record))
        summary = build_summary(load_records(self.root, custom), custom, NOW, None)
        self.assertEqual(summary["cycle_minutes"]["p50"], 30.0)


class CommandLineTest(Workspace):
    def setUp(self) -> None:
        super().setUp()
        self.write("home/config/metrics.yaml", "items_glob: 'items/*.json'\ndone_stage: merged\n")

    def run_command(self, *arguments: str) -> tuple[int, str]:
        out = io.StringIO()
        environment = {"ASTRONOUS_HOME": str(self.root / "home")}
        with mock.patch.dict(os.environ, environment), contextlib.redirect_stdout(out):
            code = metrics.main([*arguments])
        return code, out.getvalue()

    def test_summary_writes_the_file_and_prints_text(self) -> None:
        self.add_quick("a", 40)
        code, text = self.run_command("summary", "--root", str(self.root), "--now", str(NOW))
        self.assertEqual(code, 0)
        self.assertIn("Cycle", text)
        stored = json.loads((self.root / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["cycle_minutes"]["n"], 1)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".")], [])

    def test_no_write_leaves_the_directory_untouched(self) -> None:
        self.run_command("summary", "--root", str(self.root), "--no-write", "--json")
        self.assertFalse((self.root / "summary.json").exists())

    def test_forecast_prints_json_and_bad_arguments_exit_one(self) -> None:
        code, text = self.run_command("forecast", "--root", str(self.root), "--stage", "gate")
        self.assertEqual((code, json.loads(text)["confidence"]), (0, "no_data"))
        self.assertEqual(self.run_command("forecast", "--root", str(self.root))[0], 1)
        self.assertEqual(self.run_command("summary", "--root", str(self.root), "--label", "oops")[0], 1)

    def test_label_filter_narrows_the_records(self) -> None:
        self.add_quick("a", 40, labels={"risk": "high"})
        self.add_quick("b", 120, labels={"risk": "low"})
        _, text = self.run_command(
            "summary", "--root", str(self.root), "--json", "--no-write", "--label", "risk=high"
        )
        summary = json.loads(text)
        self.assertEqual((summary["cycle_minutes"]["n"], summary["cycle_minutes"]["p50"]), (1, 40.0))

    def test_window_all_includes_old_cycles_while_numeric_window_excludes_them(self) -> None:
        self.add_quick("old", 40, ended_ago=600)
        self.add_quick("new", 40, ended_ago=10)
        _, all_text = self.run_command(
            "summary", "--root", str(self.root), "--now", str(NOW), "--window", "all", "--json", "--no-write"
        )
        _, short_text = self.run_command(
            "summary", "--root", str(self.root), "--now", str(NOW), "--window", "2", "--json", "--no-write"
        )
        self.assertEqual(json.loads(all_text)["cycle_minutes"]["n"], 2)
        self.assertEqual(json.loads(short_text)["cycle_minutes"]["n"], 1)

    def test_compare_accepts_an_iso_date(self) -> None:
        code, text = self.run_command("compare", "--root", str(self.root), "--cut", "2027-01-01T00:00:00")
        self.assertEqual((code, json.loads(text)["verdict"]), (0, "inconclusive"))

    def test_cut_that_is_not_a_date_exits_1_with_a_message(self) -> None:
        for cut in ("yesterday", "nan", "inf"):
            with self.subTest(cut=cut):
                self.assertEqual(self.run_command("compare", "--root", str(self.root), "--cut", cut)[0], 1)

    def test_cut_without_a_zone_does_not_depend_on_the_machine(self) -> None:
        code = (
            "from astronous.observability.metrics import cli; print(cli._parse_time('2027-01-01T00:00:00'))"
        )
        results = set()
        for zone in ("UTC-9", "UTC+5"):
            environ = {**os.environ, "TZ": zone, "PYTHONPATH": os.pathsep.join(sys.path)}
            done = subprocess.run([sys.executable, "-c", code], env=environ, capture_output=True, check=True)
            results.add(float(done.stdout))
        self.assertEqual(results, {1798761600.0})

    def test_replay_moment_must_be_a_real_number(self) -> None:
        self.assertEqual(self.run_command("summary", "--root", str(self.root), "--now", "nan")[0], 1)

    def test_empty_summary_prints_dashes_instead_of_none(self) -> None:
        code, text = self.run_command("summary", "--root", str(self.root), "--no-write")
        self.assertEqual(code, 0)
        self.assertNotIn("None", text)
        self.assertIn("first pass -", text)


class ReviewDefectsTest(Workspace):
    def test_symlink_and_summary_path_leaving_root_are_refused(self) -> None:
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = Path(outside.name) / "secret.json"
        secret.write_text(
            json.dumps({"id": "leaked", "stage": "merged", "since": at(0), "history": []}), encoding="utf-8"
        )
        (self.root / "items").mkdir(parents=True, exist_ok=True)
        (self.root / "items/link.json").symlink_to(secret)
        records = self.records()
        self.assertEqual([item.id for item in records.items], [])
        self.assertTrue(records.warnings)
        for place in ("../escape.json", r"..\escape.json", r"C:\escape.json"):
            self.write("metrics.yaml", f"summary_file: '{place}'\n")
            with self.subTest(place), self.assertRaises(ConfigError):
                load_settings(self.root / "metrics.yaml")

    def test_rework_stage_counts_as_rework_in_time_split(self) -> None:
        history = [
            stay("build", 100, 80, "blocked"),
            stay("blocked", 80, 20, "build"),
            stay("build", 20, 0, "merged"),
        ]
        self.add_item("blocked-item", history, round=2)
        split = self.summary()["time_split_pct"]
        self.assertEqual(split, {"work_first_round": 20.0, "waiting": 0.0, "rework": 80.0})

    def test_zero_window_is_refused_and_batch_rejections_respect_window(self) -> None:
        with self.assertRaises(metrics.MetricsError):
            self.summary(window_hours=0)
        self.add_batch("old", state="landed", updated_at=at(600), items=["a"], rejected=["b", "c", "d"])
        self.add_batch("recent", state="landed", updated_at=at(10), items=["e", "f"])
        summary = self.summary(window_hours=2)
        self.assertEqual(summary["batches"]["count"], 1)
        self.assertEqual(summary["quality"]["rejected_from_batch_pct"], 0.0)

    def test_huge_integer_in_one_record_does_not_abort_load_records(self) -> None:
        self.add_quick("good", 30)
        self.write(
            "items/huge.json", json.dumps({"id": "huge", "stage": "gate", "since": 10**400, "history": []})
        )
        records = self.records()
        self.assertEqual(sorted(item.id for item in records.items), ["good", "huge"])

    def test_queue_forecast_does_not_depend_on_item_order(self) -> None:
        for index, minutes in enumerate((10, 20, 80, 15, 120, 35, 90, 5)):
            self.add_quick(f"item-{index}", minutes)
        items = list(self.records().items)
        query = ForecastQuery(queue_size=10, slots=2)
        forward = metrics.forecast(items, SETTINGS, NOW, query, random.Random(0))
        backward = metrics.forecast(list(reversed(items)), SETTINGS, NOW, query, random.Random(0))
        self.assertEqual(forward, backward)


if __name__ == "__main__":
    unittest.main()

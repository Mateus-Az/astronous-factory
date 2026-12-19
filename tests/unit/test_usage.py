"""Behavior of the usage module: reading logs, pricing, runs, quota forecast, reports and the command line."""

import io
import json
import os
import random
import sys
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError, StateError
from astronous.routing import usage
from astronous.routing.usage import quota, report, runs, stats, store
from astronous.routing.usage.forecast import forecast, use_order
from astronous.routing.usage.model import UNTRACKED, Call, Reading, Run, Tokens
from astronous.routing.usage.pricing import PriceTable
from astronous.routing.usage.settings import QuotaRules, load_settings
from astronous.routing.usage.sources import epoch, parse_sources, read_source

NOW = 1_800_000_000.0
HOUR = 3600.0


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_lines(path: Path, lines: list[dict[str, Any]], tail: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines) + tail, encoding="utf-8")


def reply(reply_id: str, at: float, output: int, directory: str = "/work/web-shop-0001") -> dict[str, Any]:
    usage_block = {"in": 2, "out": output, "cw": 100, "cr": 1000}
    return {
        "kind": "reply",
        "time": iso(at),
        "dir": directory,
        "reply": {"id": reply_id, "model": "model-a", "usage": usage_block},
    }


def reply_source(root: Path) -> dict[str, Any]:
    return {
        "provider": "agent-a",
        "root": str(root),
        "glob": "**/*.jsonl",
        "account": {"pattern": "^([^/]+)/", "default": "main"},
        "task": {"field": "dir", "pattern": "/([^/]+?)(?:-\\d{4})?$"},
        "records": {
            "where": {"kind": "reply"},
            "time": "time",
            "id": "reply.id",
            "fields": {
                "model": "reply.model",
                "dir": "dir",
                "input": "reply.usage.in",
                "output": "reply.usage.out",
                "cache_write": "reply.usage.cw",
                "cache_read": "reply.usage.cr",
            },
        },
    }


def counter_source(root: Path) -> dict[str, Any]:
    def window(name: str) -> dict[str, str]:
        return {"name": name, "used_pct": f"limits.{name}.used", "resets_at": f"limits.{name}.resets"}

    return {
        "provider": "agent-b",
        "root": str(root),
        "glob": "*.jsonl",
        "context": [{"where": {"type": "turn"}, "fields": {"model": "model", "effort": "effort"}}],
        "records": {
            "where": {"type": "count"},
            "time": "at",
            "cumulative": True,
            "input_includes_cache": True,
            "fields": {
                "input": "total.input",
                "cache_read": "total.cached",
                "output": "total.output",
                "reasoning": "total.reasoning",
            },
        },
        "quota": {"where": {"type": "count"}, "time": "at", "windows": [window("short"), window("long")]},
    }


def counter(at: float, input_tokens: int, cached: int, output: int, used: float = 10.0) -> dict[str, Any]:
    total = {"input": input_tokens, "cached": cached, "output": output, "reasoning": 5}
    limits = {name: {"used": used, "resets": NOW + 100 * HOUR} for name in ("short", "long")}
    return {"type": "count", "at": at, "total": total, "limits": limits}


def tmp_dir(case: unittest.TestCase) -> Path:
    directory = tempfile.TemporaryDirectory()
    case.addCleanup(directory.cleanup)
    return Path(directory.name)


def collect(
    case: unittest.TestCase, source: dict[str, Any], since: float = 0.0
) -> tuple[list[Call], list[Reading]]:
    return read_source(parse_sources([source])[0], since)


class ReadingLogsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tmp_dir(self)

    def test_last_line_of_a_streamed_response_wins_and_copied_turns_count_once(self) -> None:
        directory = "/work/web-shop-0001"
        write_lines(
            self.root / "acct/a.jsonl",
            [reply("m1", NOW, 10), reply("m1", NOW + 1, 40), reply("m1", NOW + 2, 120)],
        )
        write_lines(
            self.root / "acct/b.jsonl", [reply("m1", NOW + 2, 120), reply("m2", NOW + 60, 30, directory)]
        )
        calls, _ = collect(self, reply_source(self.root))
        self.assertEqual(sorted(call.tokens.output for call in calls), [30, 120])

    def test_account_comes_from_the_path_and_task_from_the_pattern(self) -> None:
        write_lines(
            self.root / "acct-one/a.jsonl", [reply("m1", NOW, 5), reply("m2", NOW + 1, 5, "/elsewhere")]
        )
        calls, _ = collect(self, reply_source(self.root))
        self.assertEqual({call.account for call in calls}, {"acct-one"})
        self.assertEqual(sorted(call.task for call in calls), ["elsewhere", "web-shop"])

    def test_usage_without_a_matching_directory_is_untracked(self) -> None:
        line = reply("m1", NOW, 5)
        del line["dir"]
        write_lines(self.root / "acct/a.jsonl", [line])
        calls, _ = collect(self, reply_source(self.root))
        self.assertEqual(calls[0].task, UNTRACKED)

    def test_half_written_last_line_and_damaged_lines_are_skipped(self) -> None:
        path = self.root / "acct/a.jsonl"
        write_lines(path, [reply("m1", NOW, 5)], tail="not json\n")
        with path.open("a") as stream:
            stream.write(json.dumps(reply("m2", NOW + 1, 7)))
        calls, _ = collect(self, reply_source(self.root))
        self.assertEqual([call.tokens.output for call in calls], [5])

    def test_files_untouched_since_the_window_are_not_read(self) -> None:
        path = self.root / "acct/a.jsonl"
        write_lines(path, [reply("m1", NOW, 5)])
        os.utime(path, (NOW - 10 * HOUR, NOW - 10 * HOUR))
        self.assertEqual(collect(self, reply_source(self.root), since=NOW - HOUR)[0], [])

    def test_calls_before_the_window_are_dropped_even_in_a_fresh_file(self) -> None:
        write_lines(self.root / "acct/a.jsonl", [reply("m1", NOW - 5 * HOUR, 5), reply("m2", NOW, 6)])
        os.utime(self.root / "acct/a.jsonl", (NOW, NOW))
        calls, _ = collect(self, reply_source(self.root), since=NOW - HOUR)
        self.assertEqual([call.tokens.output for call in calls], [6])

    def test_cached_tokens_leave_the_input_when_the_provider_counts_them_inside_it(self) -> None:
        write_lines(
            self.root / "s.jsonl",
            [{"type": "turn", "model": "model-b", "effort": "high"}, counter(NOW, 100_000, 90_000, 20)],
        )
        calls, _ = collect(self, counter_source(self.root))
        self.assertEqual((calls[0].tokens.input, calls[0].tokens.cache_read), (10_000, 90_000))
        self.assertEqual((calls[0].model, calls[0].effort), ("model-b", "high"))

    def test_running_totals_become_differences_and_a_restart_counts_from_zero(self) -> None:
        lines = [counter(NOW, 1000, 0, 100), counter(NOW + 10, 1500, 0, 160), counter(NOW + 20, 200, 0, 30)]
        write_lines(self.root / "s.jsonl", lines)
        calls, _ = collect(self, counter_source(self.root))
        self.assertEqual(
            [(call.tokens.input, call.tokens.output) for call in calls], [(1000, 100), (500, 60), (200, 30)]
        )

    def test_a_repeated_running_total_adds_no_call(self) -> None:
        write_lines(self.root / "s.jsonl", [counter(NOW, 1000, 0, 100), counter(NOW + 10, 1000, 0, 100)])
        self.assertEqual(len(collect(self, counter_source(self.root))[0]), 1)

    def test_lines_without_a_timestamp_take_the_modification_time_of_the_file(self) -> None:
        line = reply("m1", NOW, 5)
        del line["time"]
        path = self.root / "acct/a.jsonl"
        write_lines(path, [line])
        os.utime(path, (NOW - 7, NOW - 7))
        source = reply_source(self.root)
        del source["records"]["time"]
        self.assertEqual(collect(self, source)[0][0].at, NOW - 7)

    def test_quota_readings_come_from_the_same_lines(self) -> None:
        write_lines(self.root / "s.jsonl", [counter(NOW, 1000, 0, 100, used=42.0)])
        _, readings = collect(self, counter_source(self.root))
        self.assertEqual(
            sorted((item.window, item.used_pct) for item in readings), [("long", 42.0), ("short", 42.0)]
        )
        self.assertEqual(readings[0].resets_at, NOW + 100 * HOUR)

    def test_a_window_is_named_by_its_length_when_the_position_does_not_say_it(self) -> None:
        source = counter_source(self.root)
        source["quota"]["windows"] = [
            {"name": "long", "when": {"limits.short.minutes": 10080}, "used_pct": "limits.short.used"},
            {"name": "short", "when": {"limits.short.minutes": 300}, "used_pct": "limits.short.used"},
        ]
        line = counter(NOW, 1000, 0, 100, used=42.0)
        line["limits"]["short"]["minutes"] = 10080
        write_lines(self.root / "s.jsonl", [line])
        _, readings = collect(self, source)
        self.assertEqual([(item.window, item.used_pct) for item in readings], [("long", 42.0)])

    def test_placeholder_dates_from_1970_mean_no_date(self) -> None:
        self.assertIsNone(epoch(5))
        self.assertIsNone(epoch("1970-01-01T00:10:00Z"))
        self.assertEqual(epoch(iso(NOW)), NOW)
        self.assertIsNone(epoch("yesterday"))

    def test_a_source_without_a_required_key_names_it(self) -> None:
        with self.assertRaisesRegex(ConfigError, r"sources\[0\] needs `root`"):
            parse_sources([{"provider": "agent-a"}])

    def test_an_empty_value_counts_as_missing_because_an_unquoted_tilde_is_null_in_yaml(self) -> None:
        with self.assertRaisesRegex(ConfigError, r"needs `root`"):
            parse_sources([{"provider": "agent-a", "root": None}])

    def test_a_bad_pattern_is_a_configuration_error(self) -> None:
        with self.assertRaisesRegex(ConfigError, "regular expression"):
            parse_sources([{"provider": "p", "root": "r", "task": {"field": "d", "pattern": "("}}])


class PricingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.prices = PriceTable(
            {
                "model-a": {"input": 3, "output": 15, "cache_write": 3.75, "cache_read": 0.3},
                "model-a-big": {"input": 10, "output": 50, "cache_write": None, "cache_read": 1},
                "model-long": {
                    "input": 1,
                    "output": 2,
                    "cache_write": 1,
                    "cache_read": 1,
                    "long_context": {"above_tokens": 100_000, "input": 2, "cache_read": 2},
                },
            }
        )

    def test_the_longest_model_prefix_wins_and_dots_and_dates_are_ignored(self) -> None:
        tokens = Tokens(input=1_000_000)
        self.assertEqual(self.prices.cost("Model.A-20250101", tokens).usd, 3)
        self.assertEqual(self.prices.cost("model-a-big-2", tokens).usd, 10)

    def test_a_missing_tariff_is_counted_apart_and_never_priced_as_zero(self) -> None:
        cost = self.prices.cost("model-a-big", Tokens(input=1_000_000, cache_write=500))
        self.assertEqual((cost.usd, cost.unpriced_tokens), (10, 500))
        unknown = self.prices.cost("other-model", Tokens(input=700))
        self.assertEqual((unknown.usd, unknown.unpriced_tokens), (0, 700))

    def test_long_context_rates_apply_to_the_call_that_is_long(self) -> None:
        short = self.prices.cost("model-long", Tokens(input=60_000, cache_read=30_000))
        at_limit = self.prices.cost("model-long", Tokens(input=60_000, cache_read=40_000))
        long = self.prices.cost("model-long", Tokens(input=60_000, cache_read=60_000))
        self.assertEqual((short.long_context, short.usd), (False, Decimal("0.09")))
        self.assertEqual((at_limit.long_context, at_limit.usd), (False, Decimal("0.10")))
        self.assertEqual((long.long_context, long.usd), (True, Decimal("0.24")))

    def test_a_rate_that_is_not_a_number_is_a_configuration_error(self) -> None:
        with self.assertRaisesRegex(ConfigError, "prices.model-x.input"):
            PriceTable({"model-x": {"input": "cheap"}})
        with self.assertRaisesRegex(ConfigError, "above_tokens"):
            PriceTable({"model-x": {"input": 1, "long_context": {"above_tokens": "big"}}})
        free = PriceTable({"model-free": {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0}})
        self.assertEqual(free.cost("model-free", Tokens(input=100)).unpriced_tokens, 0)


def call(
    at: float, task: str = "web-shop", model: str = "model-a", origin: str = "agent-a/s1", **tokens: int
) -> Call:
    return Call("agent-a", "acct", task, model, None, at, Tokens(**tokens), origin)


class RunsTest(unittest.TestCase):
    prices = PriceTable({"model-a": {"input": 3, "output": 15, "cache_write": 1, "cache_read": 1}})

    def build(self, calls: list[Call]) -> list[Run]:
        return runs.build_runs(calls, self.prices, {"web-shop": "ui"}, 600)

    def test_silence_longer_than_the_gap_is_not_working_time(self) -> None:
        result = self.build([call(NOW, input=1), call(NOW + 120, input=1), call(NOW + 5000, input=1)])
        self.assertEqual(result[0].minutes, 2.0)

    def test_runs_split_by_session_model_and_task_and_carry_the_kind(self) -> None:
        result = self.build(
            [call(NOW, input=1), call(NOW, model="model-b", input=1), call(NOW, task="docs", input=1)]
        )
        self.assertEqual(len(result), 3)
        self.assertEqual({run.task: run.kind for run in result}, {"web-shop": "ui", "docs": "general"})

    def test_the_same_calls_give_the_same_runs_in_any_order(self) -> None:
        calls = [call(NOW + i * 10, input=i + 1, output=2 * i) for i in range(30)]
        expected = self.build(calls)
        random.Random(7).shuffle(calls)
        self.assertEqual(self.build(calls), expected)

    def test_cost_is_rounded_once_after_the_exact_sum(self) -> None:
        cheap = [call(NOW + i, input=1_000) for i in range(10)]
        self.assertEqual(self.build(cheap)[0].cost_usd, 0.03)

    def test_unpriced_tokens_mark_the_cost_as_partial(self) -> None:
        priced = self.build([call(NOW, input=50)])[0]
        self.assertFalse(priced.cost_partial)
        result = self.build([call(NOW, model="unknown-model", input=50)])[0]
        self.assertEqual((result.cost_partial, result.unpriced_tokens, result.cost_usd), (True, 50, 0.0))

    def test_a_shorter_window_never_shrinks_an_earlier_measurement(self) -> None:
        big = self.build([call(NOW, output=500)])
        small = self.build([call(NOW, output=100)])
        self.assertEqual(runs.merge_runs(big, small)[0].tokens.output, 500)
        self.assertEqual(runs.merge_runs(small, big)[0].tokens.output, 500)

    def test_merging_the_same_run_twice_keeps_one(self) -> None:
        once = self.build([call(NOW, output=5)])
        self.assertEqual(len(runs.merge_runs(once, once)), 1)


def reading(
    at: float, used: float, resets_in_hours: float | None = 100.0, window: str = "long", account: str = "a"
) -> Reading:
    resets = None if resets_in_hours is None else NOW + resets_in_hours * HOUR
    return Reading(at, "p", account, window, used, resets, "test")


def make_run(share: float | None, account: str = "a", start: float = NOW, fresh: int = 100) -> Run:
    tokens = Tokens(input=fresh)
    return Run(
        "t",
        "p",
        account,
        "m",
        None,
        "general",
        f"p/{account}/{start}",
        start,
        start + 60,
        1.0,
        tokens,
        0.0,
        False,
        0,
        0,
        share,
    )


class QuotaSeriesTest(unittest.TestCase):
    rules = QuotaRules(window_hours={"long": 168})

    def test_thinning_keeps_the_edges_and_every_change(self) -> None:
        series = [reading(NOW + i, used) for i, used in enumerate([10, 10, 10, 10, 12, 12, 12])]
        self.assertEqual([item.used_pct for item in quota.thin(series)], [10, 10, 12, 12])

    def test_small_dips_are_dropped_and_a_big_fall_restarts_the_series(self) -> None:
        series = [reading(NOW + i, used) for i, used in enumerate([50, 49, 52, 20, 22])]
        self.assertEqual([item.used_pct for item in quota.monotonic(series)], [20, 22])
        self.assertEqual([item.used_pct for item in quota.monotonic(series[:3])], [50, 52])

    def test_pace_uses_only_the_current_cycle_after_a_renewal(self) -> None:
        old = reading(NOW - 5 * HOUR, 95, resets_in_hours=-1.0)
        series = [old, reading(NOW - 2 * HOUR, 10), reading(NOW, 16)]
        speed, source = quota.pace(series, self.rules)
        self.assertEqual((speed, source), (3.0, "series"))

    def test_a_reading_of_an_earlier_cycle_is_ignored_even_without_a_big_fall(self) -> None:
        series = [
            reading(NOW - 5 * HOUR, 12, resets_in_hours=-1.0),
            reading(NOW - 3 * HOUR, 10),
            reading(NOW, 16),
        ]
        self.assertEqual(quota.pace(series, self.rules), (2.0, "series"))

    def test_a_short_series_falls_back_to_the_average_since_the_window_opened(self) -> None:
        series = [reading(NOW - 600, 30, resets_in_hours=84), reading(NOW, 30, resets_in_hours=84)]
        speed, source = quota.pace(series, self.rules)
        self.assertEqual(source, "period_average")
        self.assertAlmostEqual(speed or 0, 30 / 84)
        flat = [reading(NOW - 2 * HOUR, 30, resets_in_hours=84), reading(NOW, 30, resets_in_hours=84)]
        self.assertEqual(quota.pace(flat, self.rules)[1], "period_average")
        rising = [reading(NOW - 2 * HOUR, 10), reading(NOW - HOUR, 10), reading(NOW, 30)]
        self.assertEqual(quota.pace(rising, self.rules), (10.0, "series"))

    def test_no_series_and_no_period_means_no_pace(self) -> None:
        self.assertEqual(quota.pace([reading(NOW, 30, window="odd")], self.rules), (None, None))

    def test_a_rise_is_shared_by_fresh_tokens_among_the_runs_active_in_between(self) -> None:
        earlier = make_run(None, start=NOW - 200, fresh=500)
        light, heavy = make_run(None, start=NOW + 10, fresh=100), make_run(None, start=NOW + 20, fresh=300)
        later = make_run(None, start=NOW + 120, fresh=500)
        readings = [reading(NOW, 10), reading(NOW + 100, 18)]
        by_start = {
            run.start: run for run in quota.attribute([earlier, light, heavy, later], readings, "long")
        }
        self.assertIsNone(by_start[NOW - 200].quota_delta_pct)
        self.assertIsNone(by_start[NOW + 120].quota_delta_pct)
        self.assertAlmostEqual(by_start[NOW + 10].quota_delta_pct or 0, 8 * 101 / 402)
        self.assertAlmostEqual(by_start[NOW + 20].quota_delta_pct or 0, 8 * 301 / 402)

    def test_a_rise_across_two_cycles_is_not_attributed(self) -> None:
        readings = [reading(NOW, 10, resets_in_hours=10), reading(NOW + 100, 18, resets_in_hours=178)]
        self.assertIsNone(quota.attribute([make_run(None)], readings, "long")[0].quota_delta_pct)

    def test_readings_of_another_window_are_not_used_for_attribution(self) -> None:
        readings = [reading(NOW, 10, window="short"), reading(NOW + 100, 18, window="short")]
        self.assertIsNone(quota.attribute([make_run(None)], readings, "long")[0].quota_delta_pct)

    def test_runs_of_another_account_get_no_share(self) -> None:
        readings = [reading(NOW, 10), reading(NOW + 100, 18)]
        self.assertIsNone(quota.attribute([make_run(None, account="b")], readings, "long")[0].quota_delta_pct)

    def test_merging_readings_forgets_the_old_ones_and_repeats(self) -> None:
        stored = [reading(NOW - 20 * 86400, 5), reading(NOW, 9)]
        merged = quota.merge_readings(stored, [reading(NOW, 9)], NOW - 14 * 86400)
        self.assertEqual([item.used_pct for item in merged], [9])


class ForecastTest(unittest.TestCase):
    rules = QuotaRules(ceilings={"p": 85}, window_hours={"long": 168})

    def one(
        self,
        readings: list[Reading],
        shares: list[float | None] | None = None,
        rules: QuotaRules | None = None,
    ):
        run_list = [make_run(share, start=NOW + i) for i, share in enumerate(shares or [])]
        return forecast(readings, run_list, rules or self.rules, NOW)[0]

    def test_a_fast_climb_to_the_ceiling_is_critical(self) -> None:
        series = [reading(NOW - 3 * HOUR, 40, 120), reading(NOW - 1.5 * HOUR, 55, 120), reading(NOW, 70, 120)]
        result = self.one(series, [5.0, 5.0, 5.0])
        self.assertEqual((result.hours_to_ceiling, result.runs_left_p50, result.status), (1.5, 3, "critical"))

    def test_few_typical_runs_left_is_critical_even_when_hours_remain(self) -> None:
        series = [reading(NOW - 6 * HOUR, 58, 120), reading(NOW, 70, 120)]
        result = self.one(series, [10.0, 10.0])
        self.assertEqual((result.hours_to_ceiling, result.runs_left_p50, result.status), (7.5, 1, "critical"))

    def test_a_pace_that_reaches_the_ceiling_before_renewal_is_a_watch(self) -> None:
        series = [reading(NOW - 5 * HOUR, 40, 20), reading(NOW, 50, 20)]
        self.assertEqual(self.one(series).status, "watch")

    def test_a_pace_that_survives_until_renewal_is_ok(self) -> None:
        series = [reading(NOW - 5 * HOUR, 10, 20), reading(NOW, 12, 20)]
        self.assertEqual(self.one(series).status, "ok")

    def test_the_hours_to_the_ceiling_count_from_now_not_from_the_reading(self) -> None:
        series = [reading(NOW - 15 * HOUR, 40, 16), reading(NOW - 10 * HOUR, 50, 16)]
        result = self.one(series)
        self.assertEqual((result.hours_to_ceiling, result.status), (7.5, "watch"))

    def test_the_allowed_pace_is_the_headroom_over_the_hours_to_renewal(self) -> None:
        result = self.one([reading(NOW, 25, 30)])
        self.assertEqual(result.allowed_pace_pct_per_hour, 2.0)

    def test_no_allowed_pace_without_a_renewal_moment_or_with_one_about_to_happen(self) -> None:
        self.assertIsNone(self.one([reading(NOW, 25, None)]).allowed_pace_pct_per_hour)
        self.assertIsNone(self.one([reading(NOW, 25, 0.01)]).allowed_pace_pct_per_hour)

    def test_at_or_above_the_ceiling_is_exhausted(self) -> None:
        self.assertEqual(self.one([reading(NOW, 85, 50)]).status, "exhausted")
        self.assertEqual(self.one([reading(NOW, 86, 50)]).status, "exhausted")

    def test_a_reading_from_before_a_renewal_is_unknown_not_spent(self) -> None:
        result = self.one([reading(NOW - 2 * HOUR, 98, resets_in_hours=-1.0)])
        self.assertEqual((result.status, result.renewed_since_read, result.used_pct), ("unknown", True, 98))

    def test_the_ceiling_comes_from_the_account_then_the_provider_then_the_default(self) -> None:
        rules = QuotaRules(ceilings={"p:a": 70, "p": 85}, default_ceiling_pct=100)
        self.assertEqual(
            [rules.ceiling("p", "a"), rules.ceiling("p", "b"), rules.ceiling("q", "a")], [70, 85, 100]
        )

    def test_an_expected_account_without_readings_is_unknown_and_does_not_block_the_others(self) -> None:
        rules = QuotaRules(window_hours={"long": 168}, expected=("p:ghost",))
        result = forecast([reading(NOW, 20, 50)], [], rules, NOW)
        self.assertEqual(
            [(item.account, item.status) for item in result], [("a", "ok"), ("ghost", "unknown")]
        )
        self.assertEqual(result[1].error, "no quota reading")

    def test_runs_without_a_measured_share_do_not_count_as_zero(self) -> None:
        result = self.one([reading(NOW, 20, 50)], [None, None])
        self.assertIsNone(result.runs_left_p50)

    def test_the_use_order_starts_with_the_leftover_that_will_be_lost_first(self) -> None:
        rules = QuotaRules(main_window="long")
        readings = [
            reading(NOW, 30, 100, account="A"),
            reading(NOW, 60, 5, account="B"),
            reading(NOW - 3 * HOUR, 98, -2.0, account="C"),
            reading(NOW, 100, 50, account="D"),
        ]
        order = use_order(forecast(readings, [], rules, NOW), rules)
        self.assertEqual([item["account"] for item in order], ["B", "A", "C"])

    def test_without_any_roomy_account_the_use_order_still_lists_the_unknown_last(self) -> None:
        rules = QuotaRules(main_window="long")
        readings = [
            reading(NOW, 98, 100, account="A"),
            reading(NOW, 92, 100, account="B"),
            reading(NOW - HOUR, 20, -1.0, account="C"),
        ]
        order = use_order(forecast(readings, [], rules, NOW), rules)
        self.assertEqual([item["account"] for item in order], ["B", "A", "C"])

    def test_critical_accounts_are_left_out_of_the_use_order(self) -> None:
        series = [reading(NOW - 3 * HOUR, 40, 120), reading(NOW, 70, 120)]
        self.assertEqual(use_order(forecast(series, [], self.rules, NOW), self.rules), [])


class ReportTest(unittest.TestCase):
    def test_coverage_is_the_share_of_fresh_tokens_tied_to_a_real_task(self) -> None:
        tracked = make_run(None, fresh=300)
        lost = make_run(None, fresh=100)
        lost = Run(**{**lost.to_dict(), "task": UNTRACKED, "tokens": lost.tokens})
        self.assertEqual(report.summarize([tracked, lost], NOW, 1)["coverage_pct"], 75.0)

    def test_coverage_is_none_not_zero_when_nothing_was_measured(self) -> None:
        self.assertIsNone(report.summarize([], NOW, 1)["coverage_pct"])

    def test_groups_are_ordered_by_fresh_tokens(self) -> None:
        small, big = make_run(None, account="a", fresh=10), make_run(None, account="b", fresh=900)
        self.assertEqual(list(report.summarize([small, big], NOW, 1)["by_account"]), ["p:b", "p:a"])

    def test_the_estimate_says_when_the_p75_does_not_fit_the_headroom(self) -> None:
        samples = [make_run(share, start=NOW + i) for i, share in enumerate([1.0, 2.0, 3.0, 4.0, 5.0])]
        result = report.estimate(samples, 3.0, provider="p", account="a")
        self.assertEqual(
            (result["samples"], result["confidence"], result["fits_headroom"]), (5, "medium", False)
        )
        self.assertEqual((result["quota_pct_p50"], result["quota_pct_p75"]), (3.0, 4.0))
        self.assertIn("exceeds", result["reason"])

    def test_the_estimate_fits_when_the_headroom_is_larger(self) -> None:
        samples = [make_run(2.0, start=NOW + i) for i in range(8)]
        result = report.estimate(samples, 5.0)
        self.assertEqual((result["confidence"], result["fits_headroom"]), ("high", True))

    def test_the_estimate_filters_the_similar_runs_and_admits_having_none(self) -> None:
        result = report.estimate([make_run(2.0)], 5.0, account="nobody")
        self.assertEqual(
            (result["samples"], result["confidence"], result["reason"]), (0, "low", "no similar runs")
        )

    def test_the_estimate_without_a_headroom_reading_does_not_guess(self) -> None:
        result = report.estimate([make_run(2.0)], None)
        self.assertIsNone(result["fits_headroom"])
        no_quota = report.estimate([make_run(None)], 10.0)
        self.assertEqual(no_quota["reason"], "no quota measured in the similar runs")

    def test_cost_partial_is_true_when_any_run_in_a_group_has_unpriced_tokens(self) -> None:
        complete = make_run(None, start=NOW)
        partial = Run(
            **{**make_run(None, start=NOW + 10).to_dict(), "cost_partial": True, "tokens": Tokens(input=10)}
        )
        summary = report.summarize([complete, partial], NOW, 1)
        self.assertTrue(summary["totals"]["cost_partial"])


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = store.UsageStore(tmp_dir(self) / "usage")

    def test_secrets_and_addresses_are_masked_before_they_are_written(self) -> None:
        text = "person@example.com sk-abcdefgh12345 token=abc123 password: hunter2"
        self.assertEqual(store.mask(text), "[hidden] [hidden] [hidden] [hidden]")

    def test_a_masked_run_round_trips_through_the_store(self) -> None:
        run = Run(**{**make_run(1.5).to_dict(), "account": "person@example.com", "tokens": Tokens(input=3)})
        self.store.save_runs([run])
        self.store.save_readings([Reading(NOW, "p", "person@example.com", "long", 5.0, None, "test")])
        self.assertEqual(self.store.load_runs()[0].account, "[hidden]")
        for name in ("runs.jsonl", "readings.jsonl"):
            self.assertNotIn("example.com", (self.store.directory / name).read_text())

    def test_a_missing_store_is_empty_but_a_corrupt_one_is_an_error(self) -> None:
        self.assertEqual(self.store.load_readings(), [])
        self.store.directory.mkdir(parents=True)
        (self.store.directory / "readings.jsonl").write_text('{"read_at": 1}\n')
        with self.assertRaises(StateError):
            self.store.load_readings()
        (self.store.directory / "readings.jsonl").write_text("{broken\n")
        with self.assertRaises(StateError):
            self.store.load_readings()


class SettingsTest(unittest.TestCase):
    def test_the_defaults_load_without_a_user_file(self) -> None:
        settings = load_settings(None)
        self.assertEqual(
            (settings.idle_gap_seconds, settings.quota.main_window, settings.sources), (600, "long", ())
        )

    def test_the_user_file_overrides_key_by_key(self) -> None:
        path = tmp_dir(self) / "usage.yaml"
        path.write_text("quota:\n  critical_hours: 9\n  ceilings: {p: 80}\nidle_gap_seconds: 60\n")
        settings = load_settings(path)
        self.assertEqual(
            (settings.quota.critical_hours, settings.quota.critical_runs, settings.idle_gap_seconds),
            (9, 2, 60),
        )
        self.assertEqual(settings.quota.window_hours, {"short": 5, "long": 168})

    def test_an_unknown_quota_key_is_refused_with_the_allowed_ones(self) -> None:
        path = tmp_dir(self) / "usage.yaml"
        path.write_text("quota:\n  critcal_hours: 9\n")
        with self.assertRaisesRegex(ConfigError, "unknown keys"):
            load_settings(path)

    def test_an_unknown_top_level_key_is_refused_with_the_allowed_ones(self) -> None:
        path = tmp_dir(self) / "usage.yaml"
        path.write_text("prcies: {}\n")
        with self.assertRaisesRegex(ConfigError, "unknown keys"):
            load_settings(path)

    def test_missing_explicit_config_file_is_refused(self) -> None:
        missing = tmp_dir(self) / "nope.yaml"
        out = io.StringIO()
        code = usage.main(
            ["--config", str(missing), "summary"], environ={"ASTRONOUS_HOME": str(tmp_dir(self))}, out=out
        )
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertIn(str(missing), payload["error"])
        self.assertIn("does not exist", payload["error"])


class CommandLineTest(unittest.TestCase):
    def setUp(self) -> None:
        root = tmp_dir(self)
        self.home = root / "home"
        self.logs = root / "logs"
        self.config = root / "usage.yaml"
        self.environ = {"ASTRONOUS_HOME": str(self.home)}
        sources = [counter_source(self.logs)]
        sources[0]["task"] = {"field": "dir", "pattern": "([^/]+)$"}
        sources[0]["context"].append({"where": {"type": "turn"}, "fields": {"dir": "dir"}})
        self.config.write_text(json.dumps({"sources": sources, "quota": {"ceilings": {"agent-b": 85}}}))
        turn = {"type": "turn", "model": "model-b", "effort": "high", "dir": "/work/web-shop"}
        log = self.logs / "s.jsonl"
        write_lines(
            log,
            [turn, counter(NOW - 3 * HOUR, 1000, 0, 100, used=40.0), counter(NOW, 5000, 0, 400, used=70.0)],
        )
        os.utime(log, (NOW, NOW))

    def run_command(self, *argv: str) -> tuple[int, dict[str, Any]]:
        out = io.StringIO()
        code = usage.main(
            ["--config", str(self.config), "--now", str(NOW), *argv], environ=self.environ, out=out
        )
        return code, json.loads(out.getvalue())

    def test_collecting_twice_does_not_duplicate_anything(self) -> None:
        first = self.run_command("collect")[1]
        second = self.run_command("collect")[1]
        self.assertEqual((first["runs"], first["readings"]), (second["runs"], second["readings"]))
        self.assertEqual(first["runs"], 1)

    def test_a_critical_account_fails_the_forecast_only_when_asked(self) -> None:
        self.run_command("collect")
        healthy = self.config.parent / "healthy.json"
        healthy.write_text(json.dumps({"readings": [reading(NOW, 10.0, 50.0, account="ok-acct").to_dict()]}))
        self.run_command("record", "--input", str(healthy))
        code, plain = self.run_command("forecast")
        self.assertEqual(code, 0)
        self.assertEqual({item["status"] for item in plain["accounts"]}, {"critical", "ok"})
        self.assertTrue((self.home / "usage" / "forecast.json").exists())
        self.assertEqual(self.run_command("forecast", "--fail-on-critical")[0], 2)

    def test_collected_history_survives_the_logs_being_removed(self) -> None:
        self.run_command("collect")
        (self.logs / "s.jsonl").unlink()
        again = self.run_command("collect")[1]
        self.assertEqual((again["runs"], again["readings"]), (1, 4))

    def test_the_summary_and_the_estimate_read_what_was_collected(self) -> None:
        self.run_command("collect")
        summary = self.run_command("summary")[1]
        self.assertEqual(list(summary["by_task"]), ["web-shop"])
        self.assertTrue((self.home / "usage" / "summary.json").exists())
        extra = self.config.parent / "other.json"
        extra.write_text(
            json.dumps(
                {
                    "readings": [
                        Reading(NOW, "agent-b", "other", "long", 5.0, NOW + 50 * HOUR, "test").to_dict(),
                        Reading(NOW, "agent-b", "default", "short", 5.0, NOW + 2 * HOUR, "test").to_dict(),
                    ]
                }
            )
        )
        self.run_command("record", "--input", str(extra))
        estimate = self.run_command("estimate", "--provider", "agent-b", "--account", "default")[1]
        self.assertEqual((estimate["samples"], estimate["fits_headroom"]), (1, False))
        self.assertIn("15.00%", estimate["reason"])
        over = self.config.parent / "over.json"
        over.write_text(
            json.dumps(
                {
                    "readings": [
                        Reading(
                            NOW + 1, "agent-b", "default", "long", 90.0, NOW + 50 * HOUR, "test"
                        ).to_dict()
                    ]
                }
            )
        )
        self.run_command("record", "--input", str(over))
        clamped = self.run_command("estimate", "--provider", "agent-b", "--account", "default")[1]
        self.assertIn("0.00%", clamped["reason"])
        renewed = self.config.parent / "renewed.json"
        renewed.write_text(
            json.dumps(
                {
                    "readings": [
                        Reading(NOW + 2, "agent-b", "default", "long", 10.0, NOW - 10, "test").to_dict()
                    ]
                }
            )
        )
        self.run_command("record", "--input", str(renewed))
        stale = self.run_command("estimate", "--provider", "agent-b", "--account", "default")[1]
        self.assertIsNone(stale["fits_headroom"])

    def test_extra_readings_can_be_recorded_from_a_json_file(self) -> None:
        extra = self.config.parent / "extra.json"
        extra.write_text(json.dumps({"readings": [reading(NOW, 12.0).to_dict()]}))
        code, result = self.run_command("record", "--input", str(extra))
        self.assertEqual((code, result["readings"]), (0, 1))

    def test_secrets_in_the_input_never_reach_the_files_and_recording_twice_keeps_one(self) -> None:
        extra = self.config.parent / "extra.json"
        extra.write_text(
            json.dumps({"readings": [{**reading(NOW, 12.0).to_dict(), "account": "me@example.com"}]})
        )
        self.run_command("record", "--input", str(extra))
        self.assertEqual(self.run_command("record", "--input", str(extra))[1]["readings"], 1)
        self.assertNotIn("example.com", (self.home / "usage" / "readings.jsonl").read_text())

    def test_bad_input_prints_an_error_and_exits_one(self) -> None:
        code, result = self.run_command("record", "--input", str(self.config.parent / "missing.json"))
        self.assertEqual(code, 1)
        self.assertIn("--input", result["error"])
        self.assertEqual(self.run_command("nonsense")[0], 1)


class HostileLogsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tmp_dir(self)

    def test_numbers_that_no_count_can_hold_do_not_stop_the_collection(self) -> None:
        good = json.dumps(reply("good", NOW, 7))
        bad_count = (
            '{"kind": "reply", "time": "TIME", "reply": {"id": "b", "usage": {"in": NaN, "out": 1e999}}}'
        )
        bad_time = json.dumps({"kind": "reply", "time": 10**400, "reply": {"id": "c", "usage": {"out": 1}}})
        (self.root / "acct").mkdir()
        lines = [good, bad_count.replace("TIME", iso(NOW + 1)), bad_time]
        (self.root / "acct/a.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        calls, _ = collect(self, reply_source(self.root))
        self.assertEqual(sorted(item.tokens.output for item in calls), [0, 7])

    def test_a_quota_reading_must_be_a_finite_number(self) -> None:
        line = (
            '{"type": "count", "at": AT, "total": {}, "limits": {"short": {"used": USED, "resets": RESETS}}}'
        )
        line = line.replace("AT", str(int(NOW))).replace("RESETS", str(int(NOW + HOUR)))
        for used in ("NaN", "1e999", "-1e999"):
            (self.root / "s.jsonl").write_text(line.replace("USED", used) + "\n", encoding="utf-8")
            _, readings = collect(self, counter_source(self.root))
            self.assertEqual([], readings, used)

    def test_a_timestamp_that_is_not_a_date_is_no_date(self) -> None:
        for value in (float("inf"), float("-inf"), float("nan"), 10**400):
            self.assertIsNone(epoch(value))

    def test_a_filter_with_non_ascii_text_matches_a_line_written_with_escapes(self) -> None:
        source = reply_source(self.root)
        source["records"]["where"] = {"kind": "r\u00e9ponse"}
        line = {**reply("m1", NOW, 5), "kind": "r\u00e9ponse"}
        write_lines(self.root / "acct/a.jsonl", [line])
        self.assertIn("\\u00e9", (self.root / "acct/a.jsonl").read_text(encoding="utf-8"))
        calls, _ = collect(self, source)
        self.assertEqual([5], [item.tokens.output for item in calls])

    def test_a_log_that_cannot_be_read_is_reported_with_its_path(self) -> None:
        log = self.root / "acct/a.jsonl"
        write_lines(log, [reply("m1", NOW, 5)])
        if sys.platform == "win32":
            import msvcrt

            holder = log.open("r+b")
            self.addCleanup(holder.close)
            msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, 1)
            self.addCleanup(msvcrt.locking, holder.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            log.chmod(0)
            self.addCleanup(log.chmod, 0o600)
        with self.assertRaisesRegex(StateError, "a.jsonl"):
            collect(self, reply_source(self.root))

    def test_a_long_word_is_masked_in_linear_time(self) -> None:
        started = time.monotonic()
        self.assertEqual("a" * 40_000, store.mask("a" * 40_000))
        self.assertLess(time.monotonic() - started, 1.0)


class DeterminismTest(unittest.TestCase):
    def test_the_upper_quartile_is_the_nearest_rank(self) -> None:
        self.assertEqual(3, stats.upper_quartile([4, 1, 3, 2]))
        self.assertEqual(6, stats.upper_quartile(range(1, 9)))
        self.assertEqual(1, stats.upper_quartile([1]))

    def test_groups_with_equal_tokens_keep_one_order_whatever_the_input_order(self) -> None:
        first, second = make_run(None, account="b", fresh=10), make_run(None, account="a", fresh=10)
        for order in ([first, second], [second, first]):
            self.assertEqual(["p:a", "p:b"], list(report.summarize(order, NOW, 1)["by_account"]))

    def test_runs_that_start_together_are_listed_in_one_order(self) -> None:
        first = make_run(None)
        second = Run(**{**first.to_dict(), "model": "other", "tokens": first.tokens})
        for order in ([first, second], [second, first]):
            self.assertEqual(["m", "other"], [run.model for run in runs.merge_runs(order, [])])

    def test_readings_taken_at_the_same_moment_give_one_forecast(self) -> None:
        rules = QuotaRules(window_hours={"long": 168})
        pair = [reading(NOW, 20.0), reading(NOW, 30.0)]
        results = {forecast(order, [], rules, NOW + 60)[0].used_pct for order in (pair, pair[::-1])}
        self.assertEqual(1, len(results))

    def test_the_age_of_a_reading_is_never_negative_when_the_clock_goes_back(self) -> None:
        rules = QuotaRules(window_hours={"long": 168})
        self.assertEqual(0, forecast([reading(NOW, 20.0)], [], rules, NOW - 500)[0].age_seconds)


class ConfigurationMistakeTest(unittest.TestCase):
    def load(self, text: str) -> None:
        directory = tmp_dir(self)
        (directory / "usage.yaml").write_text(text, encoding="utf-8")
        load_settings(directory / "usage.yaml")

    def test_an_expected_account_without_a_provider_is_refused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "expected"):
            self.load("quota: {expected: [just-a-name]}")

    def test_quota_numbers_must_be_numbers(self) -> None:
        for text in (
            "quota: {critical_hours: soon}",
            "quota: {ceilings: {provider-a: high}}",
            "quota: {window_hours: {long: -1}}",
            "quota: {window_hours: {short: 5, long: 0}}",
            "quota: {series_hours: .nan}",
        ):
            with self.assertRaises(ConfigError, msg=text):
                self.load(text)

    def test_a_price_must_be_a_finite_number_of_zero_or_more(self) -> None:
        for rate in (-1, float("nan"), float("inf")):
            with self.assertRaises(ConfigError):
                PriceTable({"model-a": {"input": rate}})

    def test_a_stored_or_given_record_with_the_wrong_type_is_refused(self) -> None:
        good = reading(NOW, 12.0).to_dict()
        for change in ({"used_pct": "high"}, {"read_at": "now"}, {"read_at": float("nan")}, {"window": 5}):
            with self.assertRaises(ValueError, msg=str(change)):
                Reading.from_dict({**good, **change})
        run = make_run(None).to_dict()
        for change in (
            {"minutes": "long"},
            {"start": None},
            {"unpriced_tokens": 1.5},
            {"cost_partial": 1},
            {"tokens": {"input": 1, "output": 1.5}},
            {"tokens": {"input": 1, "output": True}},
        ):
            with self.assertRaises(ValueError, msg=str(change)):
                Run.from_dict({**run, **change})
        self.assertEqual(make_run(None), Run.from_dict(run))


class ConcurrentWritersTest(unittest.TestCase):
    def test_two_processes_recording_at_once_keep_both_readings(self) -> None:
        root = tmp_dir(self)
        environ = {"ASTRONOUS_HOME": str(root / "home")}
        for name, account in (("one", "a"), ("two", "b")):
            (root / f"{name}.json").write_text(
                json.dumps({"readings": [reading(NOW, 5.0, account=account).to_dict()]})
            )
        config = root / "usage.yaml"
        config.write_text("{}")

        def record(name: str) -> int:
            argv = [
                "--config",
                str(config),
                "--now",
                str(NOW),
                "record",
                "--input",
                str(root / f"{name}.json"),
            ]
            return usage.main(argv, environ=environ, out=io.StringIO())

        original = store.UsageStore.load_readings
        started = threading.Event()
        rivals: list[threading.Thread] = []

        def slow_load(self: store.UsageStore) -> list[Reading]:
            loaded = original(self)
            if not started.is_set():
                started.set()
                rival = threading.Thread(target=record, args=("two",))
                rivals.append(rival)
                rival.start()
                rival.join(0.5)
            return loaded

        with mock.patch.object(store.UsageStore, "load_readings", slow_load):
            self.assertEqual(0, record("one"))
        for rival in rivals:
            rival.join(5)
        kept = store.UsageStore(root / "home" / "usage").load_readings()
        self.assertEqual(["a", "b"], sorted(item.account for item in kept))


class ReviewDefectsTest(unittest.TestCase):
    def test_two_accounts_with_same_relative_log_keep_separate_runs_and_quota(self) -> None:
        prices = PriceTable({"model-a": {"input": 1, "output": 1}})
        calls = [
            Call("agent-a", "acct-a", "web-shop", "model-a", None, NOW, Tokens(input=100), "agent-a/s.jsonl"),
            Call(
                "agent-a",
                "acct-b",
                "web-shop",
                "model-a",
                None,
                NOW + 1,
                Tokens(input=200),
                "agent-a/s.jsonl",
            ),
        ]
        built = runs.build_runs(calls, prices, {}, 600)
        self.assertEqual(sorted(item.account for item in built), ["acct-a", "acct-b"])
        merged = runs.merge_runs([built[0]], [built[1]])
        self.assertEqual(sorted(item.account for item in merged), ["acct-a", "acct-b"])
        readings = [
            Reading(NOW - 10, "agent-a", "acct-a", "long", 10.0, NOW + 100 * HOUR, "test"),
            Reading(NOW + 10, "agent-a", "acct-a", "long", 20.0, NOW + 100 * HOUR, "test"),
        ]
        attributed = {
            item.account: item.quota_delta_pct for item in quota.attribute(merged, readings, "long")
        }
        self.assertAlmostEqual(attributed["acct-a"] or 0.0, 10.0)
        self.assertIsNone(attributed["acct-b"])

    def test_same_response_id_in_two_accounts_keeps_both_calls(self) -> None:
        root = tmp_dir(self)
        write_lines(root / "acct-a/s.jsonl", [reply("m1", NOW, 10)])
        write_lines(root / "acct-b/s.jsonl", [reply("m1", NOW + 1, 20)])
        calls, _ = collect(self, reply_source(root))
        self.assertEqual(
            sorted((item.account, item.tokens.output) for item in calls), [("acct-a", 10), ("acct-b", 20)]
        )

    def test_attribution_keeps_each_cycle_even_across_low_usage_renewals(self) -> None:
        cycle_1_run = make_run(None, start=NOW - 20 * HOUR, fresh=100)
        cycle_2_run = make_run(None, start=NOW - 5 * HOUR, fresh=100)
        readings = [
            Reading(NOW - 21 * HOUR, "p", "a", "long", 2.0, NOW - 10 * HOUR, "test"),
            Reading(NOW - 19 * HOUR, "p", "a", "long", 8.0, NOW - 10 * HOUR, "test"),
            Reading(NOW - 6 * HOUR, "p", "a", "long", 1.0, NOW + 150 * HOUR, "test"),
            Reading(NOW - 4 * HOUR, "p", "a", "long", 6.0, NOW + 150 * HOUR, "test"),
        ]
        by_start = {
            item.start: item.quota_delta_pct
            for item in quota.attribute([cycle_1_run, cycle_2_run], readings, "long")
        }
        self.assertAlmostEqual(by_start[cycle_1_run.start] or 0.0, 6.0)
        self.assertAlmostEqual(by_start[cycle_2_run.start] or 0.0, 5.0)

    def test_symlink_leaving_source_root_is_ignored(self) -> None:
        outer = tmp_dir(self)
        root = outer / "logs"
        secret = outer / "outside.jsonl"
        write_lines(secret, [reply("secret", NOW, 99)])
        (root / "acct").mkdir(parents=True)
        (root / "acct/escape.jsonl").symlink_to(secret)
        calls, _ = collect(self, reply_source(root))
        self.assertEqual(calls, [])

    def test_use_order_skips_account_exhausted_in_short_window(self) -> None:
        rules = QuotaRules(window_hours={"short": 5, "long": 168}, main_window="long")
        readings = [
            reading(NOW, 100.0, 2.0, window="short", account="A"),
            reading(NOW, 20.0, 10.0, window="long", account="A"),
            reading(NOW, 10.0, 2.0, window="short", account="B"),
            reading(NOW, 20.0, 50.0, window="long", account="B"),
        ]
        order = use_order(forecast(readings, [], rules, NOW), rules)
        self.assertEqual([item["account"] for item in order], ["B"])

    def test_forecast_status_is_not_ok_when_rounding_hides_imminent_ceiling(self) -> None:
        rules = QuotaRules(ceilings={"p": 85}, window_hours={"long": 168})
        series = [
            reading(NOW - HOUR, 60.0, resets_in_hours=170 / 3600),
            reading(NOW, 84.0, resets_in_hours=170 / 3600),
        ]
        result = forecast(series, [], rules, NOW)[0]
        self.assertEqual(result.status, "critical")

    def test_period_average_pace_uses_reading_time_not_current_clock(self) -> None:
        rules = QuotaRules(window_hours={"short": 5})
        window_start = NOW - 4 * HOUR
        resets = window_start + 5 * HOUR
        sample = Reading(NOW, "p", "a", "short", 40.0, resets, "test")
        # Clock stepped back to 1 hour after window open: pace must still reflect 40% over 4 hours.
        speed, source = quota.pace([sample], rules)
        self.assertEqual(source, "period_average")
        self.assertAlmostEqual(speed or 0.0, 10.0)

    def test_attribute_scales_without_quadratic_scan(self) -> None:
        run_list = [make_run(None, start=NOW + i * 100, fresh=100) for i in range(10_000)]
        readings = [reading(NOW + i * 250, 1.0 + i * 0.01) for i in range(4000)]
        started = time.process_time()
        attributed = quota.attribute(run_list, readings, "long")
        elapsed = time.process_time() - started
        self.assertLess(elapsed, 0.45)
        self.assertGreater(sum(1 for item in attributed if item.quota_delta_pct), 9000)

    def test_build_runs_is_order_independent_and_merge_keeps_quota_share(self) -> None:
        prices = PriceTable({"model-a": {"input": 1, "output": 1}})
        pair = [call(NOW, task="beta", input=10), call(NOW, task="alpha", input=10)]
        self.assertEqual(
            runs.build_runs(pair, prices, {}, 600),
            runs.build_runs(list(reversed(pair)), prices, {}, 600),
        )
        stored = [make_run(7.5, start=NOW, fresh=100)]
        recollected = [make_run(None, start=NOW, fresh=100)]
        self.assertEqual(runs.merge_runs(stored, recollected)[0].quota_delta_pct, 7.5)


if __name__ == "__main__":
    unittest.main()

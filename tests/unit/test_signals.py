"""Behavior of signals: one request per cause, regressions, flood limits, budgets, sources and the command line."""

import contextlib
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from astronous.common.errors import AdapterError, StateError
from astronous.observability.bounded_process import MAX_INPUT_BYTES, Outcome, run_bounded
from astronous.observability.signals import budget, facts, service, store
from astronous.observability.signals import cases as decide
from astronous.observability.signals.cli import main
from astronous.observability.signals.model import CLOSED, OPEN, Fact, Ledger, Limits, Operation
from astronous.observability.signals.settings import load_settings
from astronous.observability.signals.sink import OutboxSink
from astronous.observability.signals.sources import CommandSource, FileSource
from astronous.observability.signals.store import Layout

ROOT = Path(__file__).resolve().parents[2]
LIMITS = Limits(max_opens_per_window=3, window_s=3600, max_open=100, max_cases=1000, add_interval_s=600)


def make_fact(key: str = "tests", **changes: Any) -> Fact:
    base = Fact(
        "web-shop", "build_failure", key, "Build failed on main", "unit tests fail", "medium", 100.0, 1, False
    )
    return replace(base, **changes)


def settings_for(**overrides: Any) -> Any:
    return load_settings({"ASTRONOUS_HOME": "/nonexistent"}, overrides)


class DecideTest(unittest.TestCase):
    def test_same_cause_twice_opens_one_request_and_adds_to_it(self) -> None:
        first = decide.decide(Ledger(), [make_fact()], 1000.0, LIMITS)
        second = decide.decide(first.ledger, [make_fact()], 1100.0, LIMITS)
        self.assertEqual([op.action for op in first.operations], ["open"])
        self.assertEqual(second.operations, ())
        self.assertEqual(second.ledger.cases["web-shop/build_failure/tests"].occurrences, 2)

    def test_added_occurrences_are_reported_once_the_interval_passes(self) -> None:
        ledger = decide.decide(Ledger(), [make_fact()], 1000.0, LIMITS).ledger
        ledger = decide.decide(ledger, [make_fact(count=4)], 1100.0, LIMITS).ledger
        plan = decide.decide(ledger, [make_fact(count=2)], 1700.0, LIMITS)
        (operation,) = plan.operations
        self.assertEqual(operation.action, "add")
        self.assertIn("6 more", operation.text)
        self.assertEqual(plan.ledger.cases[operation.cause].unnoted, 0)

    def test_cause_returning_after_close_opens_a_new_request_marked_as_regression(self) -> None:
        opened = decide.decide(Ledger(), [make_fact()], 1000.0, LIMITS)
        closed = decide.decide(opened.ledger, [make_fact(resolved=True, time=1500.0)], 2000.0, LIMITS)
        again = decide.decide(closed.ledger, [make_fact()], 3000.0, LIMITS)
        self.assertEqual([op.action for op in closed.operations], ["close"])
        (operation,) = again.operations
        self.assertTrue(operation.regression)
        self.assertEqual(operation.previous_request_id, opened.operations[0].request_id)
        self.assertNotEqual(operation.request_id, opened.operations[0].request_id)
        self.assertTrue(operation.title.startswith("Regression"))
        self.assertEqual(again.ledger.cases[operation.cause].regressions, 1)

    def test_resolved_fact_for_unknown_or_closed_cause_does_nothing(self) -> None:
        plan = decide.decide(Ledger(), [make_fact(resolved=True)], 1000.0, LIMITS)
        self.assertEqual((plan.operations, plan.ledger.cases), ((), {}))

    def test_flood_limit_holds_the_rest_and_keeps_the_most_severe(self) -> None:
        many = [make_fact(f"k{n}", severity="low") for n in range(6)] + [
            make_fact("urgent", severity="critical")
        ]
        plan = decide.decide(Ledger(), many, 1000.0, LIMITS)
        self.assertEqual(len(plan.operations), 3)
        self.assertIn("web-shop/build_failure/urgent", {op.cause for op in plan.operations})
        self.assertEqual(len(plan.held), 4)
        later = decide.decide(plan.ledger, many, 1000.0 + 3601, LIMITS)
        self.assertEqual(len([op for op in later.operations if op.action == "open"]), 3)

    def test_open_request_limit_holds_new_causes(self) -> None:
        tight = replace(LIMITS, max_open=1, max_opens_per_window=50)
        plan = decide.decide(Ledger(), [make_fact("a"), make_fact("b")], 1000.0, tight)
        self.assertEqual(len(plan.operations), 1)
        self.assertEqual(plan.held, ("web-shop/build_failure/b",))

    def test_same_facts_in_any_order_give_the_same_plan(self) -> None:
        incoming = [
            make_fact(f"k{n % 5}", time=float(n), count=n + 1, severity="low" if n % 2 else "high")
            for n in range(40)
        ]
        incoming += [make_fact("k2", resolved=True, time=20.0, title="done")]
        expected = decide.decide(Ledger(), incoming, 1000.0, LIMITS)
        for seed in range(10):
            shuffled = random.Random(seed).sample(incoming, len(incoming))
            self.assertEqual(decide.decide(Ledger(), shuffled, 1000.0, LIMITS), expected)

    def test_a_problem_wins_a_tie_with_its_own_resolution(self) -> None:
        plan = decide.decide(Ledger(), [make_fact(resolved=True), make_fact()], 1000.0, LIMITS)
        self.assertEqual([op.action for op in plan.operations], ["open"])

    def test_oldest_closed_cases_are_pruned_and_open_ones_never(self) -> None:
        small = replace(LIMITS, max_cases=3, max_opens_per_window=100)
        ledger = Ledger()
        for number in range(6):
            ledger = decide.decide(ledger, [make_fact(f"c{number}")], 1000.0 + number, small).ledger
            ledger = decide.decide(
                ledger, [make_fact(f"c{number}", resolved=True)], 1000.0 + number, small
            ).ledger
        ledger = decide.decide(ledger, [make_fact("live")], 2000.0, small).ledger
        self.assertEqual(len(ledger.cases), 3)
        self.assertEqual(ledger.cases["web-shop/build_failure/live"].status, OPEN)
        self.assertEqual(sorted(case.status for case in ledger.cases.values()), [CLOSED, CLOSED, OPEN])

    def test_close_request_closes_the_case_of_that_request_only(self) -> None:
        plan = decide.decide(Ledger(), [make_fact("a"), make_fact("b")], 1000.0, LIMITS)
        wanted = next(op.request_id for op in plan.operations if op.cause.endswith("/a"))
        ledger, operations = decide.close_request(plan.ledger, wanted, 2000.0)
        self.assertEqual([op.action for op in operations], ["close"])
        self.assertEqual(ledger.cases["web-shop/build_failure/b"].status, OPEN)
        self.assertEqual(decide.close_request(ledger, wanted, 3000.0)[1], ())

    def test_operation_ids_do_not_depend_on_the_clock(self) -> None:
        one = decide.decide(Ledger(), [make_fact()], 1000.0, LIMITS).operations
        other = decide.decide(Ledger(), [make_fact()], 9999.0, LIMITS).operations
        self.assertEqual([op.id for op in one], [op.id for op in other])


class FactsTest(unittest.TestCase):
    def parse(self, text: str, limit: int = 100) -> facts.Batch:
        return facts.parse_batch(text, 50.0, limit)

    def entry(self, **changes: Any) -> dict[str, Any]:
        return {"project": "web-shop", "kind": "build_failure", "key": "tests", "title": "Broken", **changes}

    def test_list_object_and_lines_are_the_same_facts(self) -> None:
        entries = [self.entry(key="a"), self.entry(key="b")]
        forms = [
            json.dumps(entries),
            json.dumps({"facts": entries}),
            "\n".join(json.dumps(item) for item in entries),
        ]
        parsed = [self.parse(form).facts for form in forms]
        self.assertEqual(parsed[0], parsed[1])
        self.assertEqual(parsed[0], parsed[2])
        self.assertEqual(parsed[0][0].time, 50.0)

    def test_bad_entries_are_counted_not_guessed(self) -> None:
        bad = [
            {"kind": "x"},
            self.entry(severity="urgent"),
            self.entry(count=0),
            self.entry(count=True),
            self.entry(time=-1),
            self.entry(time=float("inf")),
            self.entry(resolved="yes"),
            self.entry(project="Web Shop"),
            self.entry(title="  "),
            "text",
            5,
        ]
        batch = self.parse(json.dumps([*bad, self.entry()]))
        self.assertEqual((len(batch.facts), batch.skipped), (1, len(bad)))

    def test_control_characters_and_length_are_cleaned(self) -> None:
        batch = self.parse(json.dumps([self.entry(title="a\x1b[31mb" + "x" * 500, detail="d" * 9000)]))
        self.assertNotIn("\x1b", batch.facts[0].title)
        self.assertEqual((len(batch.facts[0].title), len(batch.facts[0].detail)), (200, 4000))

    def test_text_that_is_not_json_and_too_many_entries_are_errors(self) -> None:
        with self.assertRaises(StateError):
            self.parse("not json at all")
        with self.assertRaises(StateError):
            self.parse(json.dumps([self.entry(key=str(n)) for n in range(5)]), limit=4)

    def test_empty_output_means_no_facts(self) -> None:
        self.assertEqual(self.parse("  \n").facts, ())

    def test_measurements_are_separated_from_facts(self) -> None:
        batch = self.parse(json.dumps([{"project": "web-shop", "metric": "build_s", "samples": [1, 2]}]))
        self.assertEqual((batch.facts, len(batch.measurements)), ((), 1))


class BudgetTest(unittest.TestCase):
    LIMIT = budget.Budget("build_s", 100.0, "max", "s", 3.0, 0.05, 0.1)

    def test_a_value_inside_the_noise_of_the_limit_is_borderline_and_raises_nothing(self) -> None:
        verdict = budget.evaluate(self.LIMIT, [103.0, 104.0, 102.0], [])
        self.assertEqual(verdict.status, "borderline")
        self.assertIsNone(budget.verdict_fact(self.LIMIT, verdict, "web-shop", 1.0))

    def test_a_value_beyond_the_noise_is_over_the_budget(self) -> None:
        verdict = budget.evaluate(self.LIMIT, [130.0, 128.0, 131.0], [])
        fact = budget.verdict_fact(self.LIMIT, verdict, "web-shop", 1.0)
        self.assertEqual(verdict.status, "over")
        self.assertIsNotNone(fact)
        self.assertFalse(fact.resolved if fact else True)

    def test_noisy_history_widens_the_margin(self) -> None:
        noisy = [60.0, 140.0, 80.0, 120.0, 70.0, 130.0]
        self.assertEqual(budget.evaluate(self.LIMIT, [125.0], noisy).status, "borderline")
        self.assertEqual(budget.evaluate(self.LIMIT, [125.0], [99.0] * 6).status, "over")

    def test_slower_than_the_baseline_is_a_regression_even_under_the_limit(self) -> None:
        verdict = budget.evaluate(self.LIMIT, [60.0, 61.0, 60.0], [40.0, 41.0, 40.0, 39.0, 40.0])
        self.assertEqual(verdict.status, "regressed")

    def test_small_changes_in_a_stable_baseline_are_ok(self) -> None:
        verdict = budget.evaluate(self.LIMIT, [41.0, 42.0], [40.0, 41.0, 40.0, 39.0, 40.0])
        self.assertEqual(verdict.status, "ok")
        self.assertTrue((budget.verdict_fact(self.LIMIT, verdict, "web-shop", 1.0) or make_fact()).resolved)

    def test_a_minimum_budget_breaks_when_the_value_is_too_low(self) -> None:
        floor = replace(self.LIMIT, metric="rps", direction="min", limit=1000.0)
        self.assertEqual(budget.evaluate(floor, [700.0], []).status, "over")
        self.assertEqual(budget.evaluate(floor, [1500.0], []).status, "ok")

    def test_only_good_values_join_the_baseline(self) -> None:
        good = budget.evaluate(self.LIMIT, [50.0], [])
        bad = budget.evaluate(self.LIMIT, [300.0], [])
        self.assertEqual(budget.next_baseline((1.0,), good), (1.0, 50.0))
        self.assertEqual(budget.next_baseline((1.0,), bad), (1.0,))
        long = tuple(float(n) for n in range(100))
        self.assertEqual(len(budget.next_baseline(long, good)), budget.BASELINE_LENGTH)


class SourcesTest(unittest.TestCase):
    def command(self, code: str, **changes: Any) -> CommandSource:
        base = {
            "name": "demo",
            "argv": (sys.executable, "-c", code),
            "every_s": 0.0,
            "timeout_s": 5.0,
            "max_bytes": 10_000,
        }
        return CommandSource(**{**base, **changes})

    def test_command_source_returns_what_the_program_prints(self) -> None:
        self.assertEqual(self.command("print('[]')").read().strip(), "[]")

    def test_command_source_refuses_failure_silence_and_flood(self) -> None:
        with self.assertRaises(AdapterError):
            self.command("raise SystemExit(4)").read()
        with self.assertRaises(AdapterError):
            self.command("import time; time.sleep(30)", timeout_s=0.3).read()
        with self.assertRaises(StateError):
            self.command("print('x' * 100000)", max_bytes=1000).read()
        with self.assertRaises(AdapterError):
            self.command("", argv=("/nonexistent/program",)).read()

    def test_command_source_is_not_given_a_shell(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder, "marker")
            argv = (sys.executable, "-c", "import sys; print('[]')", f"; touch {marker}")
            self.command("", argv=argv).read()
            self.assertFalse(marker.exists())

    def test_file_source_reads_a_missing_file_as_empty_and_refuses_a_large_one(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "facts.json")
            self.assertEqual(FileSource("f", path, 0.0, 100).read(), "")
            path.write_text("x" * 200)
            with self.assertRaises(StateError):
                FileSource("f", path, 0.0, 100).read()


class BoundedProcessTest(unittest.TestCase):
    """A program that started a child of its own, which writes to a file for as long as it lives."""

    CHILD = (
        "import sys, time\n"
        "while True:\n"
        "    with open(sys.argv[1], 'a') as stream:\n"
        "        stream.write('.')\n"
        "    time.sleep(0.02)\n"
    )
    PARENT = (
        "import pathlib, subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
        "while not pathlib.Path(sys.argv[2]).exists():\n"
        "    time.sleep(0.01)\n"
    )

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.pulse = Path(folder.name, "pulse")

    def run_family(self, ending: str, **limits: Any) -> Outcome:
        argv = [sys.executable, "-c", self.PARENT + ending, self.CHILD, str(self.pulse)]
        return run_bounded(argv, **limits)

    def assert_child_ended(self) -> None:
        size = self.pulse.stat().st_size
        self.assertGreater(size, 0)
        time.sleep(0.5)
        self.assertEqual(self.pulse.stat().st_size, size)

    def test_program_that_runs_too_long_is_ended_with_its_children(self) -> None:
        done = self.run_family("print('early', flush=True)\ntime.sleep(60)\n", timeout_s=3.0)
        self.assertEqual((done.timed_out, done.too_long, done.exit_code), (True, False, 137))
        self.assertEqual(done.output.strip(), b"early")
        self.assert_child_ended()

    def test_program_that_prints_too_much_is_ended_with_its_children(self) -> None:
        done = self.run_family(
            "print('x' * 100000, flush=True)\ntime.sleep(60)\n", timeout_s=30.0, max_output_bytes=1000
        )
        self.assertEqual((done.timed_out, done.too_long, done.exit_code), (False, True, 137))
        self.assertEqual(done.output, b"x" * 1000)
        self.assert_child_ended()

    def test_largest_input_reaches_a_program_that_prints_before_it_reads(self) -> None:
        code = "import sys; print('y' * 200000, flush=True); print(len(sys.stdin.buffer.read()))"
        done = run_bounded([sys.executable, "-c", code], stdin=b"z" * MAX_INPUT_BYTES)
        self.assertTrue(done.clean)
        self.assertEqual(done.output.split()[-1], str(MAX_INPUT_BYTES).encode())


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.layout = Layout(Path(self.folder.name))

    def batch(self, *entries: Fact) -> facts.Batch:
        return facts.Batch(tuple(entries), 0, ())

    def outbox(self) -> list[dict[str, Any]]:
        return [json.loads(path.read_text()) for path in sorted(self.layout.outbox.glob("*.json"))]

    def test_ingest_writes_one_operation_and_remembers_the_cause(self) -> None:
        settings = settings_for()
        report = service.ingest(settings, self.layout, [self.batch(make_fact())], 1000.0)
        service.ingest(settings, self.layout, [self.batch(make_fact())], 1010.0)
        self.assertEqual(len(report.opened), 1)
        self.assertEqual([item["action"] for item in self.outbox()], ["open"])
        self.assertEqual(store.load(self.layout).cases["web-shop/build_failure/tests"].occurrences, 2)

    def test_a_crash_after_sending_and_before_saving_repeats_the_same_operation_id(self) -> None:
        settings = settings_for()
        sink = OutboxSink(self.layout.outbox, 100)

        class Crashing:
            def send(self, operation: Operation) -> None:
                sink.send(operation)
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            service.ingest(settings, self.layout, [self.batch(make_fact())], 1000.0, Crashing())
        self.assertEqual(store.load(self.layout).cases, {})
        service.ingest(settings, self.layout, [self.batch(make_fact())], 2000.0)
        self.assertEqual(len(self.outbox()), 1)
        self.assertEqual(len(store.load(self.layout).cases), 1)

    def test_a_crash_while_adding_repeats_the_same_operation_id_whatever_the_time(self) -> None:
        settings = settings_for(add_interval_s=0)
        service.ingest(settings, self.layout, [self.batch(make_fact())], 1000.0)
        sink = OutboxSink(self.layout.outbox, 100)

        class Crashing:
            def send(self, operation: Operation) -> None:
                sink.send(operation)
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            service.ingest(settings, self.layout, [self.batch(make_fact())], 2000.0, Crashing())
        service.ingest(settings, self.layout, [self.batch(make_fact())], 3000.0)
        self.assertEqual(sorted(item["action"] for item in self.outbox()), ["add", "open"])

    def test_a_cycle_waits_while_another_process_holds_the_ledger(self) -> None:
        finished = threading.Event()
        worker = threading.Thread(
            target=lambda: (
                service.ingest(settings_for(), self.layout, [self.batch(make_fact())], 1000.0),
                finished.set(),
            )
        )
        with store.locked(self.layout):
            worker.start()
            self.assertFalse(finished.wait(0.4))
        self.assertTrue(finished.wait(5))
        worker.join()

    def test_a_corrupt_ledger_is_refused_not_read_as_empty(self) -> None:
        self.layout.state.write_text("{not json")
        with self.assertRaises(StateError):
            service.ingest(settings_for(), self.layout, [], 1.0)
        self.layout.state.write_text(
            '{"cases": {"a": {"cause": "b"}}, "opened": [], "last_read": {}, "baselines": {}}'
        )
        with self.assertRaises(StateError):
            service.ingest(settings_for(), self.layout, [], 1.0)

    def test_two_processes_at_once_open_the_request_once(self) -> None:
        line = json.dumps(
            [{"project": "web-shop", "kind": "build_failure", "key": "tests", "title": "Broken"}]
        )
        source = Path(self.folder.name, "in.json")
        source.write_text(line)
        environ = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "ASTRONOUS_HOME": self.folder.name}
        command = [
            sys.executable,
            "-m",
            "astronous.observability.signals",
            "--state-dir",
            self.folder.name,
            "ingest",
            str(source),
        ]
        processes = [subprocess.Popen(command, env=environ, stdout=subprocess.PIPE) for _ in range(6)]
        outputs = [json.loads(process.communicate()[0]) for process in processes]
        self.assertEqual(sum(len(output["opened"]) for output in outputs), 1)
        self.assertEqual(len(self.outbox()), 1)
        self.assertEqual(store.load(self.layout).cases["web-shop/build_failure/tests"].occurrences, 6)

    def test_a_full_outbox_stops_the_cycle_and_changes_nothing(self) -> None:
        settings = settings_for(outbox_max_files=1)
        service.ingest(settings, self.layout, [self.batch(make_fact("a"))], 1000.0)
        with self.assertRaises(StateError):
            service.ingest(settings, self.layout, [self.batch(make_fact("b"))], 1001.0)
        self.assertEqual(len(store.load(self.layout).cases), 1)

    def test_poll_reads_command_and_file_sources_and_reports_a_failing_one(self) -> None:
        fact_json = json.dumps(
            [{"project": "web-shop", "kind": "error_group", "key": "g1", "title": "TypeError"}]
        )
        path = Path(self.folder.name, "facts.json")
        path.write_text(fact_json)
        sources = [
            {"name": "tracker", "type": "command", "argv": [sys.executable, "-c", f"print({fact_json!r})"]},
            {"name": "ci", "type": "file", "path": str(path)},
            {"name": "broken", "type": "command", "argv": [sys.executable, "-c", "raise SystemExit(1)"]},
        ]
        report = service.poll(settings_for(sources=sources), self.layout, 1000.0)
        self.assertEqual(len(report.opened), 1)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("broken", report.errors[0])

    def test_a_source_that_is_not_due_is_not_read(self) -> None:
        marker = Path(self.folder.name, "runs")
        code = f"open({str(marker)!r}, 'a').write('x'); print('[]')"
        sources = [{"name": "slow", "type": "command", "argv": [sys.executable, "-c", code], "every_s": 300}]
        settings = settings_for(sources=sources)
        for now in (1000.0, 1100.0, 1400.0):
            service.poll(settings, self.layout, now)
        self.assertEqual(marker.read_text(), "xx")

    def test_a_failed_source_is_tried_again_next_cycle(self) -> None:
        sources = [
            {
                "name": "bad",
                "type": "command",
                "argv": [sys.executable, "-c", "raise SystemExit(2)"],
                "every_s": 3600,
            }
        ]
        settings = settings_for(sources=sources)
        service.poll(settings, self.layout, 1000.0)
        self.assertEqual(len(service.poll(settings, self.layout, 1001.0).errors), 1)

    def test_measurements_become_facts_through_the_budget_and_the_baseline_survives(self) -> None:
        settings = settings_for(budgets={"web-shop": {"build_s": {"limit": 100, "unit": "s"}}})
        slow = facts.Batch((), 0, ({"project": "web-shop", "metric": "build_s", "samples": [150, 151, 149]},))
        fine = facts.Batch((), 0, ({"project": "web-shop", "metric": "build_s", "samples": [50, 51, 49]},))
        unknown = facts.Batch((), 0, ({"project": "web-shop", "metric": "other", "samples": [1]},))
        report = service.ingest(settings, self.layout, [slow, unknown], 1000.0)
        self.assertEqual((len(report.opened), report.skipped), (1, 1))
        self.assertEqual(store.load(self.layout).baselines["web-shop/build_s"], ())
        closed = service.ingest(settings, self.layout, [fine], 2000.0)
        self.assertEqual(len(closed.closed), 1)
        self.assertEqual(store.load(self.layout).baselines["web-shop/build_s"], (50.0,))

    def test_malformed_measurements_are_skipped(self) -> None:
        settings = settings_for(budgets={"web-shop": {"build_s": {"limit": 100}}})
        bad = [
            {"project": "web-shop", "metric": "build_s", "samples": []},
            {"project": "web-shop", "metric": "build_s", "samples": ["a"]},
            {"project": "web-shop", "metric": "build_s", "samples": [float("nan")]},
        ]
        report = service.ingest(settings, self.layout, [facts.Batch((), 0, tuple(bad))], 1.0)
        self.assertEqual((report.skipped, report.opened), (3, ()))

    def test_close_then_return_is_a_regression_through_the_service(self) -> None:
        settings = settings_for()
        opened = service.ingest(settings, self.layout, [self.batch(make_fact())], 1000.0)
        service.close(settings, self.layout, opened.opened[0], 2000.0)
        service.ingest(settings, self.layout, [self.batch(make_fact())], 3000.0)
        regression = [item for item in self.outbox() if item["regression"]]
        self.assertEqual(len(regression), 1)
        self.assertEqual(regression[0]["previous_request_id"], opened.opened[0])

    def test_ten_thousand_causes_stay_within_the_limits_and_a_fast_cycle(self) -> None:
        settings = settings_for(max_opens_per_window=50, max_open=200)
        many = self.batch(*[make_fact(f"k{n}", time=float(n)) for n in range(10_000)])
        started = time.monotonic()
        report = service.ingest(settings, self.layout, [many], 1000.0)
        self.assertLess(time.monotonic() - started, 20.0)
        self.assertEqual((len(report.opened), len(report.held)), (50, 9950))


class SettingsAndCommandTest(unittest.TestCase):
    def test_unknown_and_malformed_settings_are_refused(self) -> None:
        from astronous.common.errors import ConfigError

        for bad in (
            {"nothing": 1},
            {"max_open": 0},
            {"window_s": -1},
            {"sources": [{"name": "a", "type": "ftp"}]},
            {"sources": [{"name": "a", "type": "command", "argv": "echo hi"}]},
            {
                "sources": [
                    {"name": "a", "type": "file", "path": "x"},
                    {"name": "a", "type": "file", "path": "y"},
                ]
            },
            {"budgets": {"web-shop": {"m": {"limit": 1, "direction": "up"}}}},
            {"budgets": {"web-shop": {"m": {}}}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                settings_for(**bad)

    def run_cli(self, folder: str, *argv: str, stdin: str = "") -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(
                ["--state-dir", folder, *argv], {"ASTRONOUS_HOME": folder}, io.StringIO(stdin), lambda: 1000.0
            )
        return code, out.getvalue()

    def test_ingest_status_and_close_through_the_command_line(self) -> None:
        text = json.dumps(
            [{"project": "web-shop", "kind": "build_failure", "key": "tests", "title": "Broken"}]
        )
        with tempfile.TemporaryDirectory() as folder:
            code, output = self.run_cli(folder, "ingest", "-", stdin=text)
            opened = json.loads(output)["opened"][0]
            self.assertEqual(code, 0)
            self.assertEqual(len(json.loads(self.run_cli(folder, "status")[1])["open"]), 1)
            self.assertEqual(json.loads(self.run_cli(folder, "close", opened)[1])["closed"], [opened])
            self.assertEqual(json.loads(self.run_cli(folder, "status")[1])["open"], [])

    def test_bad_input_exits_two_and_a_failing_source_exits_three(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_cli(folder, "ingest", "-", stdin="nope")[0], 2)
            self.assertEqual(self.run_cli(folder, "ingest", str(Path(folder, "missing")))[0], 2)
            config = Path(folder, "config")
            config.mkdir()
            config.joinpath("signals.yaml").write_text(
                f"sources:\n  - {{name: bad, type: command, argv: ['{sys.executable}', '-c', 'raise SystemExit(1)']}}\n"
            )
            self.assertEqual(self.run_cli(folder, "poll")[0], 3)


if __name__ == "__main__":
    unittest.main()

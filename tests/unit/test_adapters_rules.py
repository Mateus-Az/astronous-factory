"""Declarations, events and endings as data: no process is started here."""

import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.adapters import (
    AdapterDefinition,
    Assignment,
    Cause,
    Step,
    WindowReading,
    parse_definition,
    read_quota,
)
from astronous.adapters.command import plan
from astronous.adapters.environment import allowed, wrapped
from astronous.adapters.events import Pause, Signals, cause_of_end, fold, read_events, with_exit
from astronous.adapters.model import render
from astronous.adapters.output import OutputReader
from astronous.common.errors import AdapterError, ConfigError

EVENTS = {
    "start": ["agent-cli", "{model}"],
    "events": "json_lines",
    "session": {"field": "session.id"},
    "ended": {"event": {"type": "result"}},
    "quota": {"event": {"type": "error", "error.code": "limit"}, "reset_field": "resets_at", "pause": "1h"},
    "login": {"event": {"type": "error", "error.code": "login"}},
    "silence": "20m",
}
TEXT = {"start": ["agent-cli"], "quota": {"exit": [75], "error_output": "limit reached", "pause": "30m"}}


def definition(**changes: Any) -> AdapterDefinition:
    return parse_definition("agent", {**EVENTS, **changes})


class DeclarationTest(unittest.TestCase):
    def refused(self, settings: Any) -> str:
        with self.assertRaises(ConfigError) as caught:
            parse_definition("agent", settings)
        return str(caught.exception)

    def test_units_become_numbers(self) -> None:
        parsed = definition()
        assert parsed.quota is not None
        self.assertEqual((parsed.silence_s, parsed.quota.pause_s), (1200.0, 3600.0))

    def test_each_mistake_names_its_place(self) -> None:
        cases = {
            "start: must be a list": {"start": "agent-cli run"},
            "start: is required": {},
            "start: unknown placeholder 'token'": {"start": ["agent-cli", "{token}"]},
            "silense: unknown key": {**TEXT, "silense": "1m"},
            "quota: `exit` and `error_output`": {**TEXT, "quota": {"exit": [75], "pause": "1h"}},
            "quota: needs `pause`": {**TEXT, "quota": {"exit": [75], "error_output": "limit"}},
            "events: must be json_lines": {**EVENTS, "events": "none"},
            "input: `file` and the placeholder": {**TEXT, "input": "file"},
            "resume: needs `session`": {**TEXT, "resume": ["agent-cli", "resume"]},
            "silence: must be a duration": {**TEXT, "silence": 20},
            "quota_reading: needs `windows`": {**TEXT, "quota_reading": {"command": ["limits"]}},
            "quota_reading: window week needs `used`": {
                **TEXT,
                "quota_reading": {"command": ["limits"], "windows": {"week": {"field": "used"}}},
            },
            "quota_reading: `every` must be 1m": {
                **TEXT,
                "quota_reading": {
                    "command": ["limits"],
                    "every": "5s",
                    "windows": {"week": {"used": "used"}},
                },
            },
            "quota_reading: `command` may only use": {
                **TEXT,
                "quota_reading": {"command": ["limits", "{model}"], "windows": {"week": {"used": "used"}}},
            },
            "quota_reading: `length` of window week must be above zero": {
                **TEXT,
                "quota_reading": {"command": ["limits"], "windows": {"week": {"used": "u", "length": "0d"}}},
            },
            "events: must be json_lines, because": {
                **TEXT,
                "quota_reading": {"windows": {"week": {"used": "used"}}},
            },
        }
        for message, settings in cases.items():
            with self.subTest(message):
                self.assertIn(f"adapters.agent.{message}", self.refused(settings))

    def test_every_mistake_is_listed_at_once(self) -> None:
        message = self.refused({"start": "x", "silence": 1, "input": "pipe"})
        for key in ("start", "silence", "input"):
            self.assertIn(f"adapters.agent.{key}:", message)

    def test_a_value_is_never_read_as_a_template(self) -> None:
        self.assertEqual(render(("{model}",), {"model": "{effort} x", "effort": "high"}), ("{effort} x",))

    def test_a_placeholder_without_a_value_is_an_error(self) -> None:
        with self.assertRaisesRegex(AdapterError, "effort"):
            render(("--effort", "{effort}"), {"effort": ""})


class EventTest(unittest.TestCase):
    def end(self, events: list[dict[str, Any]], exit_code: int | None) -> tuple[Cause, Signals]:
        parsed, signals = definition(), Signals()
        for event in events:
            signals = fold(parsed, signals, event)
        return cause_of_end(parsed, signals, exit_code), signals

    def test_endings(self) -> None:
        result = {"type": "result"}
        limit = {"type": "error", "error": {"code": "limit"}}
        cases: list[tuple[list[dict[str, Any]], int | None, Cause]] = [
            ([result], 0, Cause.OK),
            ([result], 2, Cause.EXIT),
            ([], 0, Cause.CRASH),
            ([], None, Cause.CRASH),
            ([], 127, Cause.LAUNCH),
            ([limit], 1, Cause.QUOTA),
            ([limit], None, Cause.QUOTA),
            ([limit, result], 0, Cause.OK),
            ([{"type": "error", "error": {"code": "login"}}], 1, Cause.LOGIN),
        ]
        for events, exit_code, expected in cases:
            with self.subTest(events=events, exit_code=exit_code):
                self.assertIs(self.end(events, exit_code)[0], expected)

    def test_the_reset_time_is_read_in_every_usual_form(self) -> None:
        forms = (1_900_000_000, 1_900_000_000_000, "1900000000", "2030-03-17T17:46:40Z")
        for form in forms:
            with self.subTest(form):
                event = {"type": "error", "error": {"code": "limit"}, "resets_at": form}
                pause = self.end([event], 1)[1].pause
                assert pause is not None
                self.assertEqual(pause.seconds_from(1_899_999_940.0), 60.0)

    def test_a_useless_reset_time_falls_back_to_the_declared_pause(self) -> None:
        for form in (None, "soon", "2030-03-17T17:46:40", float("inf"), True, 5):
            with self.subTest(form):
                event = {"type": "error", "error": {"code": "limit"}, "resets_at": form}
                pause = self.end([event], 1)[1].pause
                assert pause is not None
                self.assertEqual(pause.seconds_from(1000.0), 3600.0)

    def test_quota_windows_are_read_from_events_and_the_last_reading_of_each_counts(self) -> None:
        week = {
            "event": {"type": "limits", "window": "seven_day"},
            "used": "used",
            "full": 1,
            "resets": "until",
        }
        short = {
            "event": {"type": "limits", "window": "five_hour"},
            "used": "used",
            "full": 1,
            "resets": "until",
        }
        rule = {"windows": {"week": week, "short": short}}
        told: dict[str, Any] = {"type": "limits", "window": "seven_day", "used": 0.46, "until": 5000}
        events = [
            told,
            {**told, "used": 0.47},
            {"type": "limits", "window": "five_hour", "used": 0.02, "until": -1},
            {"type": "message", "window": "seven_day", "used": 0.9},
            {**told, "used": None},
        ]
        signals = Signals()
        for event in events:
            signals = fold(definition(quota_reading=rule), signals, event)
        self.assertEqual(signals.quota, {"week": WindowReading(47.0, 5000.0), "short": WindowReading(2.0)})

    def test_answer_of_the_quota_program_is_one_object_or_lines(self) -> None:
        rule = definition(quota_reading={"command": ["limits"], "windows": {"week": {"used": "week.used"}}})
        assert rule.quota_reading is not None
        for printed in (
            '{\n "week": {"used": "47%"}\n}',
            'hello\n{"week": {"used": 12}}\n{"week": {"used": 47}}\n',
        ):
            self.assertEqual(read_quota(rule.quota_reading, printed), {"week": WindowReading(47.0)})
        for printed in ("47%", '{"week": {"used": true}}', '{"week": {"used": NaN}}', "", "[1]"):
            self.assertEqual(read_quota(rule.quota_reading, printed), {})

    def test_exit_code_and_text_only_count_together(self) -> None:
        parsed = parse_definition("agent", TEXT)
        both = with_exit(parsed, Signals(), 75, "fatal: limit reached\n")
        self.assertEqual(both.pause, Pause(Cause.QUOTA, None, 1800.0))
        self.assertIsNone(with_exit(parsed, Signals(), 1, "limit reached").pause)
        self.assertIsNone(with_exit(parsed, Signals(), 75, "another problem").pause)

    def test_lines_that_are_not_objects_are_ignored(self) -> None:
        lines = ["", "text", "[1]", "3", '{"type": 1}', "{broken", "[" * 100_000]
        self.assertEqual(list(read_events(lines)), [{"type": 1}])


class OutputReaderTest(unittest.TestCase):
    def test_lines_are_read_once_and_only_when_complete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output"
            path.write_bytes(b"one\ntw")
            reader = OutputReader(path)
            self.assertEqual(reader.new_lines(), ["one"])
            with path.open("ab") as stream:
                stream.write(b"o\nlast")
            self.assertEqual(reader.new_lines(), ["two"])
            self.assertEqual(reader.last_lines(), ["last"])
            self.assertEqual(reader.last_lines(), [])

    def test_an_endless_line_does_not_stop_the_reader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output"
            path.write_bytes(b"x" * (3 << 20) + b"\nnext\n")
            self.assertEqual(OutputReader(path).new_lines()[-1], "next")


class PreparationTest(unittest.TestCase):
    def test_only_known_variables_pass(self) -> None:
        environ = {"PATH": "/bin", "FACTORY_SECRET": "x", "API_KEY": "y"}
        self.assertEqual(allowed(environ), {"PATH": "/bin"})

    def test_a_memory_limit_needs_an_amount(self) -> None:
        wrap = ("limiter", "{memory}")
        with self.assertRaisesRegex(AdapterError, "memory"):
            wrapped(("run",), Assignment(Path("/"), wrap=wrap))
        self.assertEqual(
            wrapped(("run",), Assignment(Path("/"), memory=7, wrap=wrap)), ("limiter", "7", "run")
        )

    def test_a_step_runs_once_for_each_variant_it_names(self) -> None:
        steps = (Step("build", ("make",)), Step("capture", ("capture", "{variant}")))
        planned = plan(steps, ("phone", "desktop"))
        self.assertEqual(
            [(item["order"], item["variant"], item["command"]) for item in planned],
            [(0, "", ["make"]), (1, "phone", ["capture", "phone"]), (1, "desktop", ["capture", "desktop"])],
        )


if __name__ == "__main__":
    unittest.main()

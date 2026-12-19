"""Behavior of output_digest: finding errors, building the summary, the files it writes, and the command line."""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import ConfigError
from astronous.observability import output_digest
from astronous.observability.output_digest import history, store
from astronous.observability.output_digest.cli import main
from astronous.observability.output_digest.command import Completed, run_command
from astronous.observability.output_digest.model import Request
from astronous.observability.output_digest.scan import (
    ErrorUnit,
    clean_lines,
    error_signature,
    find_error_units,
    normalize,
    split_lines,
)
from astronous.observability.output_digest.service import Runtime, digest
from astronous.observability.output_digest.settings import Settings, load_settings
from astronous.observability.output_digest.summary import cut_line, format_ranges, summarize

SRC = Path(__file__).resolve().parents[2] / "src"
NOW = 1_800_000_000


def numbered(total: int, errors: dict[int, str] | None = None) -> str:
    """`total` lines of progress; `errors` maps a 1-based line number to its text."""
    errors = errors or {}
    return "".join(f"{errors.get(n, f'step {n} done')}\n" for n in range(1, total + 1))


class TemporaryHome(unittest.TestCase):
    """A data directory of its own, a fixed clock and the default settings."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.environ = {"ASTRONOUS_HOME": str(self.home)}
        self.now = NOW
        self.settings = self.settings_with()

    def settings_with(self, **overrides: Any) -> Settings:
        return load_settings(self.environ, overrides)

    def run_digest(
        self, data: bytes | str, request: Request | None = None, **environ: str
    ) -> output_digest.Digest:
        runtime = Runtime(environ={**self.environ, **environ}, clock=lambda: self.now, pid=4242)
        return digest(data, request or Request(), self.settings, runtime)

    @property
    def root(self) -> Path:
        return self.home / "logs" / "output_digest"

    def index(self) -> list[dict[str, Any]]:
        path = self.root / "index.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def full_outputs(self) -> list[Path]:
        return sorted(self.root.rglob("*.log")) if self.root.exists() else []


class ScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = load_settings({"ASTRONOUS_HOME": "/nonexistent"}).rules

    def units(self, text: str) -> list[ErrorUnit]:
        return find_error_units(split_lines(text), self.rules)

    def test_lines_are_split_on_newlines_only_and_a_final_newline_adds_nothing(self) -> None:
        self.assertEqual(split_lines("a\nb\n"), ["a", "b"])
        self.assertEqual(split_lines("a b\x0cc\nd"), ["a b\x0cc", "d"])
        self.assertEqual(split_lines(""), [])

    def test_colors_and_carriage_returns_are_removed_from_shown_lines(self) -> None:
        self.assertEqual(clean_lines(["\x1b[31merror\x1b[0m: bad", "10%\r20%"]), ["error: bad", "10% 20%"])

    def test_known_failure_markers_are_errors(self) -> None:
        for line in [
            "main.c:3: error: expected ';'",
            "ld: undefined reference to `run'",
            "12 - suite_a (Failed)",
            "***Timeout  30.01 sec",
            "not ok 4 - parses",
            "E   assert 1 == 2",
            "FAILED: obj/main.o",
            "2 tests failed",
        ]:
            self.assertEqual(len(self.units(line + "\n")), 1, line)

    def test_clean_summaries_are_not_errors(self) -> None:
        for line in [
            "0 errors, 0 warnings",
            "errors=0",
            "100% tests passed, 0 tests failed out of 9",
            "cc -Werror -c a.c",
        ]:
            self.assertEqual(self.units(line + "\n"), [], line)

    def test_progress_line_with_an_error_word_in_a_file_name_is_not_an_error(self) -> None:
        self.assertEqual(self.units("[3/9] Building CXX object src/error.cpp.o\n"), [])

    def test_failed_in_a_file_name_of_a_progress_line_is_not_a_hard_error(self) -> None:
        self.assertEqual(self.units("[3/9] Building CXX object tests/failed.cpp.o\n"), [])

    def test_progress_line_that_failed_is_an_error(self) -> None:
        self.assertEqual(len(self.units("[3/9] Building CXX object src/a.cpp.o FAILED\n")), 1)

    def test_traceback_is_one_block_ending_with_its_exception_line(self) -> None:
        text = "start\nTraceback (most recent call last):\n  File 'a.py', line 1\n    run()\nValueError: bad\nnext\n"
        self.assertEqual(self.units(text), [ErrorUnit(1, 4)])
        truncated = "Traceback (most recent call last):\n  File 'a.py', line 1\n"
        self.assertEqual(self.units(truncated), [ErrorUnit(0, 1)])

    def test_failed_test_list_is_one_block_without_a_closing_line(self) -> None:
        text = "The following tests FAILED:\n\t 3 - parser (Failed)\n\t 4 - lexer (Failed)\nErrors while running\n"
        self.assertEqual(self.units(text), [ErrorUnit(0, 2), ErrorUnit(3, 3)])

    def test_signature_is_equal_when_only_numbers_and_hashes_change(self) -> None:
        first = ["error: build 41 failed at 0x7ffd12ab (commit 3f2a9c1d)"]
        second = ["error: build 97 failed at 0x1234ffff (commit aa00bb11)"]
        signatures = [
            error_signature(lines, find_error_units(lines, self.rules), 1, self.rules)
            for lines in (first, second)
        ]
        self.assertEqual(signatures[0], signatures[1])
        self.assertNotEqual(signatures[0], "")

    def test_signature_uses_the_first_line_of_the_first_two_units_only(self) -> None:
        lines = ["error: one", "error: two", "error: three"]
        signature = error_signature(lines, find_error_units(lines, self.rules), 1, self.rules)
        self.assertEqual(signature, "error: one | error: two")

    def test_signature_falls_back_to_the_last_line_on_failure_and_is_empty_on_success(self) -> None:
        lines = ["setup", "all quiet", "", "gave up silently", ""]
        self.assertEqual(error_signature(lines, [], 3, self.rules), "gave up silently")
        self.assertEqual(error_signature(lines, [], 0, self.rules), "")

    def test_signature_is_lower_case_and_at_most_200_characters(self) -> None:
        self.assertEqual(len(normalize("Error " * 100, self.rules)), 200)
        self.assertEqual(normalize("ERROR   Line 5", self.rules), "error line 0")


class SummaryTest(TemporaryHome):
    def summary(self, text: str, exit_code: int | None = 1) -> output_digest.Digest:
        return self.run_digest(text, Request(exit_code=exit_code))

    def test_error_hidden_in_the_middle_is_shown_with_its_line_number(self) -> None:
        text = numbered(220, {110: "error: undefined reference to `run'", 115: "test 7 ***Failed"})
        result = self.summary(text, 7)
        self.assertTrue(result.shortened)
        self.assertIn("L110: error: undefined reference", result.text)
        self.assertIn("L115: test 7 ***Failed", result.text)
        self.assertIn("step 1 done", result.text)
        self.assertIn("step 220 done", result.text)
        self.assertNotIn("step 100 done", result.text)

    def test_summary_names_the_exit_code_size_and_full_output_at_top_and_bottom(self) -> None:
        result = self.summary(numbered(220), 7)
        lines = result.text.splitlines()
        self.assertTrue(lines[0].startswith("[output_digest] exit=7 | 220 lines |"), lines[0])
        self.assertEqual(lines[0].split("full output: ")[1], str(result.log_path))
        self.assertEqual(lines[-1], f"[output_digest] full output: {result.log_path}")

    def test_errors_in_the_first_and_last_lines_are_not_listed_again(self) -> None:
        text = numbered(220, {3: "error: early", 218: "error: late", 100: "error: middle"})
        result = self.summary(text)
        self.assertEqual(result.text.count("error: early"), 1)
        self.assertEqual(result.text.count("error: late"), 1)
        self.assertEqual((result.errors_in_omitted, result.errors_shown), (1, 1))

    def test_repeated_error_is_listed_once_with_where_it_came_back(self) -> None:
        text = numbered(
            300,
            {
                100: "error: timeout after 10 s",
                101: "error: timeout after 20 s",
                150: "error: timeout after 30 s",
            },
        )
        result = self.summary(text)
        self.assertEqual(result.text.count("error: timeout"), 1)
        self.assertIn("(same also at: L101, L150)", result.text)
        self.assertEqual(result.errors_in_omitted, 1)

    def test_a_traceback_repeats_only_when_all_its_lines_are_identical(self) -> None:
        block = ["Traceback (most recent call last):", "  File 'a.py'", "KeyError: {}"]
        lines = [
            *(f"step {n}" for n in range(60)),
            *block[:2],
            "KeyError: 'a'",
            *block[:2],
            "KeyError: 'b'",
            *(f"step {n}" for n in range(100)),
        ]
        lines_2 = [*lines[:63], *block[:2], "KeyError: 'a'", *lines[66:]]
        self.assertEqual(self.summary("\n".join(lines)).errors_in_omitted, 2)
        self.assertEqual(self.summary("\n".join(lines_2)).errors_in_omitted, 1)

    def test_tracebacks_that_differ_only_in_numbers_are_two_errors(self) -> None:
        def block(line: int) -> list[str]:
            return ["Traceback (most recent call last):", f"  File 'a.py', line {line}", "KeyError: 'a'"]

        lines = [
            *(f"step {n}" for n in range(60)),
            *block(10),
            *block(20),
            *(f"step {n}" for n in range(100)),
        ]
        self.assertEqual(self.summary("\n".join(lines)).errors_in_omitted, 2)

    def test_more_errors_than_the_limit_say_how_many_and_where_the_rest_is(self) -> None:
        self.settings = self.settings_with(max_errors=3)
        text = numbered(400, {n: f"error: kind-{chr(97 + n)}" for n in range(100, 107)})
        result = self.summary(text)
        self.assertIn("errors in the omitted part: 3 of 7", result.text)
        self.assertIn("L100: error: kind-", result.text)
        self.assertNotIn("L103: ", result.text)
        self.assertIn("(only in the full output: L103-L106)", result.text)
        exact = self.summary(numbered(400, {n: f"error: kind-{chr(97 + n)}" for n in range(100, 103)}))
        self.assertNotIn("only in the full output", exact.text)

    def test_failure_without_a_recognized_error_line_asks_for_the_full_output(self) -> None:
        self.assertIn("no error line was recognized", self.summary(numbered(220), 9).text)
        self.assertNotIn("no error line was recognized", self.summary(numbered(220), 0).text)

    def test_summary_fits_the_byte_limit_and_ends_with_the_full_output_path(self) -> None:
        text = numbered(2000, {n: "error: " + "x" * 300 + f" {n}z" for n in range(100, 1900, 7)})
        result = self.summary(text)
        self.assertLessEqual(len(result.text.encode()), 8192)
        self.assertTrue(result.text.endswith(f"full output: {result.log_path}"))
        self.assertIn("L100: error: ", result.text)

    def test_one_huge_line_is_cut_without_breaking_a_character_and_saved_whole(self) -> None:
        text = "naïve café über " * 2500
        result = self.summary(text, 0)
        self.assertTrue(result.shortened)
        self.assertIn(f"[{len(text)} chars]", result.text)
        self.assertLessEqual(len(result.text.encode()), 8192)
        result.text.encode("utf-8")
        assert result.log_path is not None
        self.assertEqual(result.log_path.read_text(encoding="utf-8"), text)

    def test_few_very_long_lines_do_not_repeat_between_first_and_last_lines(self) -> None:
        text = "".join(f"line-{n}-" + "y" * 2000 + "\n" for n in range(10))
        result = self.summary(text, 0)
        self.assertTrue(result.shortened)
        for n in range(10):
            self.assertEqual(result.text.count(f"line-{n}-"), 1)

    def test_byte_limit_takes_first_and_last_lines_before_it_takes_errors(self) -> None:
        # The footer names the saved file, so a longer temporary folder takes room from the lines.
        extra = max(0, len(str(self.root)) - len("/tmp/tmp12345678/logs/output_digest"))
        errors = {250 + i: f"error: distinct-{chr(97 + i)}" for i in range(4)}
        text = numbered(500, errors)
        self.settings = self.settings_with(
            max_bytes=550 + extra, min_summary_bytes=300, head_lines=60, tail_lines=60, max_errors=4
        )
        result = self.summary(text)
        self.assertEqual((result.errors_in_omitted, result.errors_shown), (4, 4))
        self.assertLessEqual(len(result.text.encode()), 550 + extra)
        few = ["head " + "a" * 80] * 4 + [f"error: kind-{chr(97 + i)}" for i in range(4)]
        few_settings = self.settings_with(
            max_bytes=320, min_summary_bytes=1, head_lines=10, tail_lines=10, max_errors=4
        )
        few_summary = summarize(
            few, [ErrorUnit(4 + i, 4 + i) for i in range(4)], "hdr", "ftr", few_settings, 1
        )
        self.assertEqual(few_summary.errors_shown, 4)
        many = numbered(400, {100 + i: f"error: msg-{chr(97 + i)} " + "x" * 35 for i in range(8)})
        self.settings = self.settings_with(
            max_bytes=450 + extra, min_summary_bytes=1, head_lines=10, tail_lines=10, max_errors=8
        )
        shrunk_errors = self.summary(many)
        self.assertNotIn("byte limit", shrunk_errors.text)
        self.assertIn("only in the full output", shrunk_errors.text)

    def test_hard_cut_keeps_the_footer_and_never_splits_a_character(self) -> None:
        footer = "[output_digest] full output: /x/y.log"
        lines = ["error: " + "é" * 400]
        for limit in range(300, 306):
            settings = self.settings_with(max_bytes=limit, min_summary_bytes=1)
            result = summarize(lines, [ErrorUnit(0, 0)], "h" * 100, footer, settings, 1)
            self.assertLessEqual(len(result.text.encode()), limit)
            self.assertTrue(result.text.endswith(footer))
            self.assertIn("h" * 100, result.text)
            self.assertIn("byte limit", result.text)
            self.assertNotIn("\ufffd", result.text)
        tiny = summarize(
            lines,
            [ErrorUnit(0, 0)],
            "h" * 100,
            footer,
            self.settings_with(max_bytes=20, min_summary_bytes=1),
            1,
        )
        self.assertTrue(tiny.text.startswith("\n... [cut"))
        self.assertTrue(tiny.text.endswith(footer))

    def test_summary_may_be_larger_than_max_bytes_up_to_min_summary_bytes(self) -> None:
        self.settings = self.settings_with(max_bytes=500, min_summary_bytes=3000)
        size = len(self.summary(numbered(200)).text.encode())
        self.assertTrue(500 < size <= 3000, size)
        self.assertIn("step 25 done", self.summary(numbered(200)).text)

    def test_long_last_lines_are_cut_like_the_first_ones(self) -> None:
        result = self.summary(numbered(200) + "z" * 1000 + "\n")
        self.assertIn("[1000 chars]", result.text)
        self.assertNotIn("z" * 401, result.text)

    def test_ranges_and_cut_lines(self) -> None:
        self.assertEqual(format_ranges([679, 680, 681, 700], 30), "L679-L681, L700")
        self.assertEqual(format_ranges([1, 3, 5, 6], 2), "L1, L3 +2 lines")
        self.assertEqual(cut_line("abc", 3), "abc")
        self.assertEqual(cut_line("abcd", 3), "abc... [4 chars]")


class DigestTest(TemporaryHome):
    def test_short_output_passes_untouched_and_leaves_no_file(self) -> None:
        text = "one\ntwo\nthree\n"
        result = self.run_digest(text, Request(exit_code=0))
        self.assertEqual((result.text, result.shortened, result.log_path), (text, False, None))
        self.assertFalse(self.home.joinpath("logs").exists())

    def test_output_on_the_limit_is_short_and_one_more_line_is_not(self) -> None:
        self.assertFalse(self.run_digest(numbered(120)).shortened)
        self.assertTrue(self.run_digest(numbered(121)).shortened)
        self.assertFalse(self.run_digest("x" * 8192).shortened)
        self.assertTrue(self.run_digest("x" * 8193).shortened)

    def test_empty_output_passes_untouched(self) -> None:
        result = self.run_digest("", Request(exit_code=0))
        self.assertEqual((result.text, result.total_lines, result.shortened), ("", 0, False))

    def test_long_output_is_saved_whole_under_the_data_directory_by_scope(self) -> None:
        text = numbered(220, {110: "error: boom"})
        result = self.run_digest(text, Request(exit_code=1, scope="web-shop", label="build"))
        self.assertEqual(result.log_path, self.root / "web-shop" / "20270115-080000-build-4242.log")
        assert result.log_path is not None
        self.assertEqual(result.log_path.read_bytes(), text.encode())

    def test_output_without_a_scope_goes_to_the_general_folder(self) -> None:
        result = self.run_digest(numbered(220))
        assert result.log_path is not None
        self.assertEqual(result.log_path.parent, self.root / "general")

    def test_dirty_names_are_cleaned_and_cannot_leave_the_folder(self) -> None:
        result = self.run_digest(numbered(220), Request(label="a b/c;d", scope="../.."))
        assert result.log_path is not None
        self.assertEqual(result.log_path.parent, self.root / "general")
        self.assertIn("-abcd-", result.log_path.name)
        self.assertEqual(store.safe_name("x" * 100, "n", 48), "x" * 48)
        self.assertEqual(store.safe_name("///", "n", 48), "n")

    def test_two_calls_in_the_same_second_keep_both_full_outputs(self) -> None:
        first = self.run_digest("a\n" * 300)
        second = self.run_digest("b\n" * 300)
        assert first.log_path and second.log_path
        self.assertNotEqual(first.log_path, second.log_path)
        self.assertEqual(second.log_path.name, first.log_path.name.replace(".log", "-1.log"))
        self.assertEqual(first.log_path.read_text(), "a\n" * 300)
        self.assertEqual(second.log_path.read_text(), "b\n" * 300)
        self.assertEqual([p.name for p in first.log_path.parent.iterdir() if p.name.startswith(".")], [])

    def test_explicit_log_file_is_written_even_for_short_output(self) -> None:
        target = self.home / "evidence" / "proof.txt"
        result = self.run_digest("ok\n", Request(exit_code=0, log_file=target))
        self.assertEqual(result.log_path, target)
        self.assertEqual(target.read_text(), "ok\n")
        self.assertEqual(result.text, "ok\n")
        self.assertFalse(self.root.exists())

    @unittest.skipIf(sys.platform == "win32", "reason: Windows refuses to replace a file that is open")
    def test_replacing_a_file_never_changes_what_a_reader_already_opened(self) -> None:
        target = self.home / "proof.txt"
        target.write_text("old")
        with target.open() as reader:
            store.write_replacing(target, b"new")
            self.assertEqual(reader.read(), "old")
        self.assertEqual(target.read_text(), "new")

    @unittest.skipUnless(sys.platform == "win32", "reason: only Windows refuses to replace an open file")
    def test_a_file_that_is_open_on_windows_is_kept_whole_and_the_writer_is_told(self) -> None:
        target = self.home / "proof.txt"
        target.write_text("old")
        with target.open() as reader:
            with self.assertRaises(PermissionError):
                store.write_replacing(target, b"new")
            self.assertEqual(reader.read(), "old")
        self.assertEqual([path.name for path in self.home.iterdir()], ["proof.txt"])
        self.assertEqual(target.read_text(), "old")

    def test_a_failed_replacement_leaves_no_temporary_file_behind(self) -> None:
        target = self.home / "proof.txt"
        target.mkdir()
        with self.assertRaises(OSError):
            store.write_replacing(target, b"new")
        self.assertEqual(list(self.home.glob(".*")), [])

    def test_explicit_log_file_replaces_the_old_one_in_one_step(self) -> None:
        target = self.home / "proof.txt"
        target.write_text("old")
        self.run_digest(numbered(220), Request(log_file=target))
        self.assertEqual(target.read_text(), numbered(220))
        self.assertEqual([p.name for p in self.home.iterdir() if p.name.startswith(".")], [])

    def test_invalid_bytes_are_replaced_in_the_summary_and_kept_in_the_full_output(self) -> None:
        data = b"ok \xff\xfe\n" * 300
        result = self.run_digest(data)
        assert result.log_path is not None
        self.assertEqual(result.log_path.read_bytes(), data)
        self.assertIn("�", result.text)

    def test_switch_off_by_environment_shows_everything_and_writes_nothing(self) -> None:
        text = numbered(300, {100: "error: boom"})
        for value in ("0", "off", "FALSE", "no"):
            result = self.run_digest(text, Request(exit_code=1), ASTRONOUS_OUTPUT_DIGEST=value)
            self.assertEqual((result.text, result.shortened, result.log_path), (text, False, None), value)
        self.assertFalse(self.home.joinpath("logs").exists())

    def test_other_switch_values_keep_it_on(self) -> None:
        self.assertTrue(self.run_digest(numbered(300), ASTRONOUS_OUTPUT_DIGEST="on").shortened)

    def test_raw_request_shows_everything_and_writes_nothing(self) -> None:
        result = self.run_digest(numbered(300), Request(exit_code=1, raw=True, log_file=self.home / "x.log"))
        self.assertEqual((result.text, result.shortened), (numbered(300), False))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_unwritable_log_folder_shows_the_whole_text_with_a_warning(self) -> None:
        blocker = self.home / "blocker"
        blocker.write_text("a file, not a folder")
        text = numbered(300, {100: "error: boom"})
        result = self.run_digest(text, Request(exit_code=1, log_dir=blocker / "logs"))
        self.assertEqual((result.text, result.shortened), (text, False))
        self.assertIn("could not save the full output", result.warnings[0])


class IndexTest(TemporaryHome):
    def failing(self, number: int) -> str:
        return numbered(200, {90: f"error: test {number} broke at line {number * 1000}"})

    def test_each_shortened_call_adds_one_record_with_sizes_and_signature(self) -> None:
        self.run_digest(self.failing(41), Request(exit_code=1, label="build", scope="web-shop"))
        self.run_digest(self.failing(97), Request(exit_code=1, label="build", scope="web-shop"))
        first, second = self.index()
        self.assertLess(first["bytes_out"], first["bytes_in"])
        self.assertEqual(first["signature"], second["signature"])
        self.assertEqual(
            sorted(first),
            ["bytes_in", "bytes_out", "errors", "exit_code", "file", "name", "signature", "task", "ts"],
        )
        self.assertEqual(
            (first["name"], first["task"], first["errors"], first["ts"]), ("build", "web-shop", 1, NOW)
        )
        self.assertTrue(first["file"].endswith("-build-4242.log"))

    def test_short_output_that_succeeded_leaves_no_record(self) -> None:
        self.run_digest("a\nb\nc\n", Request(exit_code=0))
        self.run_digest("a\nb\nc\n", Request())
        self.assertEqual(self.index(), [])

    def test_short_output_that_failed_leaves_a_record_without_a_file(self) -> None:
        result = self.run_digest("error: nope\n", Request(exit_code=3))
        self.assertEqual(result.text, "error: nope\n")
        (record,) = self.index()
        self.assertEqual((record["file"], record["exit_code"], record["signature"]), (None, 3, "error: nope"))
        self.assertEqual(self.full_outputs(), [])

    def test_long_output_that_succeeded_is_recorded_with_an_empty_signature(self) -> None:
        self.run_digest(numbered(200), Request(exit_code=0))
        (record,) = self.index()
        self.assertEqual(record["signature"], "")

    def test_the_same_error_three_times_is_flagged_from_the_second_with_the_count(self) -> None:
        results = []
        for number in (1, 2, 3):
            results.append(self.run_digest(self.failing(number), Request(exit_code=1)))
            self.now += 10
        self.assertNotIn("REPEATED", results[0].text)
        self.assertIn(
            "REPEATED: this error already appeared 1 time(s) in the last 120 minutes", results[1].text
        )
        self.assertIn("REPEATED: this error already appeared 2 time(s)", results[2].text)
        self.assertEqual([r.earlier_occurrences for r in results], [0, 1, 2])
        self.assertIn(f"(last full output: {results[1].log_path})", results[2].text)

    def test_repeated_notice_comes_under_the_header_and_names_the_last_full_output(self) -> None:
        first = self.run_digest(self.failing(1), Request(exit_code=1))
        second = self.run_digest(self.failing(2), Request(exit_code=1))
        lines = second.text.splitlines()
        self.assertTrue(lines[1].startswith("[output_digest] REPEATED"))
        self.assertIn(f"(last full output: {first.log_path})", lines[1])

    def test_repeated_notice_on_short_output_goes_at_the_end(self) -> None:
        self.run_digest("error: disk full\n", Request(exit_code=1))
        result = self.run_digest("error: disk full\n", Request(exit_code=1))
        self.assertTrue(result.text.startswith("error: disk full\n[output_digest] REPEATED"))
        self.assertEqual(result.text.count("\n"), 2)

    def test_another_error_is_not_flagged(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1))
        other = numbered(200, {90: "error: something else entirely"})
        self.assertNotIn("REPEATED", self.run_digest(other, Request(exit_code=1)).text)

    def test_success_is_never_flagged(self) -> None:
        self.run_digest(numbered(200), Request(exit_code=0))
        self.assertNotIn("REPEATED", self.run_digest(numbered(200), Request(exit_code=0)).text)

    def test_an_error_older_than_the_window_is_not_flagged(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1))
        self.now += 120 * 60
        self.assertIn("REPEATED", self.run_digest(self.failing(2), Request(exit_code=1)).text)

    def test_an_error_just_past_the_window_is_not_flagged(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1))
        self.now += 120 * 60 + 1
        self.assertNotIn("REPEATED", self.run_digest(self.failing(2), Request(exit_code=1)).text)

    def test_the_same_error_in_another_task_is_not_flagged(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1, scope="task-a"))
        self.assertNotIn(
            "REPEATED", self.run_digest(self.failing(2), Request(exit_code=1, scope="task-b")).text
        )
        self.assertIn("REPEATED", self.run_digest(self.failing(3), Request(exit_code=1, scope="task-a")).text)

    def test_task_variable_wins_over_the_scope(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1, scope="one"), ASTRONOUS_TASK="job-7")
        self.assertIn(
            "REPEATED",
            self.run_digest(self.failing(2), Request(exit_code=1, scope="two"), ASTRONOUS_TASK="job-7").text,
        )
        self.assertEqual(self.index()[0]["task"], "job-7")

    def test_without_a_task_any_earlier_call_counts(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1, scope="task-a"))
        self.assertIn("REPEATED", self.run_digest(self.failing(2), Request(exit_code=1)).text)

    def test_switched_off_never_flags_and_the_index_does_not_grow(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1))
        result = self.run_digest(self.failing(2), Request(exit_code=1), ASTRONOUS_OUTPUT_DIGEST="off")
        self.assertNotIn("REPEATED", result.text)
        self.assertEqual(len(self.index()), 1)

    def test_a_broken_index_does_not_stop_the_summary_and_is_reported(self) -> None:
        (self.root / "index.jsonl").mkdir(parents=True)
        result = self.run_digest(self.failing(1), Request(exit_code=1))
        self.assertTrue(result.shortened)
        self.assertIn("could not update the index", result.warnings[0])

    def test_damaged_lines_in_the_index_are_skipped(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1))
        with (self.root / "index.jsonl").open("a", encoding="utf-8") as stream:
            stream.write('not json\n[1, 2]\n{"signature": "x", "ts": "soon"}\n')
        self.assertIn("REPEATED", self.run_digest(self.failing(2), Request(exit_code=1)).text)

    def test_only_the_end_of_a_large_index_is_read_and_a_cut_line_is_skipped(self) -> None:
        line = history.Record(NOW, "x", "", 1, 1, 1, 1, "same", None).to_line() + "\n"
        raw = (line * 3).encode()
        self.assertEqual(len(history.parse_tail(raw)), 3)
        self.assertEqual(len(history.parse_tail(raw[10:])), 2)
        path = self.home / "index.jsonl"
        path.write_bytes(raw)
        self.assertEqual(store.read_tail(path, 40), raw[-40:])
        self.assertEqual(store.read_tail(path, 10_000), raw)
        self.assertEqual(store.read_tail(self.home / "missing", 10), b"")

    def test_a_record_with_a_bad_time_is_ignored_not_fatal(self) -> None:
        self.run_digest(self.failing(1), Request(exit_code=1))
        damaged = {"signature": "error: test 0 broke at line 0", "ts": "soon"}
        with (self.root / "index.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(damaged) + "\n")
        result = self.run_digest(self.failing(2), Request(exit_code=1))
        self.assertEqual(result.earlier_occurrences, 1)

    def test_a_record_is_one_line_under_2_kb(self) -> None:
        result = self.run_digest(
            numbered(200, {90: "error: " + "z" * 5000}), Request(exit_code=1, label="l" * 500)
        )
        self.assertIsNotNone(result.log_path)
        (line,) = (self.root / "index.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(line.encode()), 2048)


class SettingsTest(TemporaryHome):
    def write_user_file(self, text: str) -> None:
        path = self.home / "config" / "output_digest.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")

    def test_user_file_replaces_defaults_and_overrides_replace_the_file(self) -> None:
        self.write_user_file("max_lines: 10\nhead_lines: 3\n")
        self.assertEqual(self.settings_with().max_lines, 10)
        self.assertEqual(self.settings_with(max_lines=20).max_lines, 20)
        self.assertEqual(self.settings_with(max_lines=20).head_lines, 3)
        self.assertEqual(self.settings_with().tail_lines, 45)

    def test_log_dir_setting_moves_the_files_and_a_request_still_wins(self) -> None:
        elsewhere = self.home / "elsewhere"
        self.settings = self.settings_with(log_dir=str(elsewhere))
        first = self.run_digest(numbered(200), Request(exit_code=1))
        assert first.log_path is not None
        self.assertEqual(first.log_path.parent, elsewhere / "general")
        self.assertTrue((elsewhere / "index.jsonl").exists())
        second = self.run_digest(numbered(200), Request(log_dir=self.home / "request"))
        assert second.log_path is not None
        self.assertEqual(second.log_path.parent, self.home / "request" / "general")

    def test_log_dir_setting_expands_the_home_mark(self) -> None:
        self.assertEqual(self.settings_with(log_dir="~/digests").log_dir, Path.home() / "digests")
        self.assertIsNone(self.settings_with().log_dir)

    def test_log_dir_must_be_a_path(self) -> None:
        with self.assertRaisesRegex(ConfigError, "log_dir"):
            self.settings_with(log_dir=5)

    def test_extra_error_patterns_add_to_the_defaults(self) -> None:
        self.write_user_file("extra_error_patterns: ['CUSTOM_ALARM']\n")
        rules = self.settings_with().rules
        self.assertEqual(len(find_error_units(["CUSTOM_ALARM raised", "error: plain"], rules)), 2)

    def test_error_patterns_can_be_replaced_and_blocks_can_be_added(self) -> None:
        self.write_user_file("error_patterns: ['BOOM']\nblocks: [{start: '^PANIC'}]\n")
        rules = self.settings_with().rules
        self.assertEqual(find_error_units(["error: plain", "BOOM"], rules), [ErrorUnit(1, 1)])
        self.assertEqual(find_error_units(["PANIC now", "  detail", "after"], rules), [ErrorUnit(0, 1)])

    def test_unknown_keys_are_refused_by_name(self) -> None:
        self.write_user_file("max_line: 10\n")
        with self.assertRaisesRegex(ConfigError, "max_line"):
            self.settings_with()
        (self.home / "config" / "output_digest.yaml").unlink()
        with self.assertRaisesRegex(ConfigError, "bogus"):
            self.settings_with(bogus=1)

    def test_bad_values_are_refused_with_a_message_that_says_what_to_fix(self) -> None:
        for bad in (
            {"max_bytes": 0},
            {"max_errors": -1},
            {"max_lines": "many"},
            {"head_lines": True},
            {"error_patterns": ["("]},
            {"blocks": [{}]},
            {"blocks": [{"start": "x", "closing_line": "yes"}]},
            {"extra_error_patterns": [""]},
            {"off_values": "no"},
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, "output_digest"):
                self.settings_with(**bad)

    def test_zero_errors_may_be_shown_and_a_file_that_is_not_a_mapping_is_refused(self) -> None:
        self.assertEqual(self.settings_with(max_errors=0).max_errors, 0)
        self.write_user_file("- a\n- b\n")
        with self.assertRaisesRegex(ConfigError, "mapping"):
            self.settings_with()

    def test_user_limits_change_what_counts_as_short(self) -> None:
        self.settings = self.settings_with(max_lines=5)
        self.assertTrue(self.run_digest(numbered(6)).shortened)
        self.assertFalse(self.run_digest(numbered(5)).shortened)


class CommandTest(unittest.TestCase):
    def test_exit_code_and_both_streams_come_back(self) -> None:
        done = run_command(
            [
                sys.executable,
                "-c",
                "import sys; print('out'); print('err', file=sys.stderr); raise SystemExit(42)",
            ]
        )
        self.assertEqual(done.exit_code, 42)
        self.assertEqual(sorted(done.output.split()), [b"err", b"out"])

    def test_missing_command_exits_127_with_a_message(self) -> None:
        done = run_command(["definitely-not-a-command-xyz"])
        self.assertEqual(done.exit_code, 127)
        self.assertIn(b"command not found", done.output)

    def test_file_without_permission_to_run_exits_126(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "script.sh"
            script.write_text("#!/bin/sh\n")
            script.chmod(0o644)
            self.assertEqual(run_command([str(script)]).exit_code, 126)

    @unittest.skipIf(sys.platform == "win32", "reason: POSIX signals do not exist on Windows")
    def test_command_killed_by_a_signal_exits_128_plus_the_signal(self) -> None:
        self.assertEqual(run_command(["sh", "-c", "kill -9 $$"]).exit_code, 137)

    def test_run_command_restores_signal_handlers_after_finishing(self) -> None:
        before_term = signal.getsignal(signal.SIGTERM)
        before_int = signal.getsignal(signal.SIGINT)
        self.assertEqual(run_command([sys.executable, "-c", "pass"]).exit_code, 0)
        self.assertIs(signal.getsignal(signal.SIGTERM), before_term)
        self.assertIs(signal.getsignal(signal.SIGINT), before_int)

    @unittest.skipIf(sys.platform == "win32", "reason: Windows cannot pass a signal on; it ends the group")
    def test_the_command_gets_the_same_signal_as_the_caller(self) -> None:
        script = "trap 'echo got-TERM; exit 0' TERM; trap 'echo got-INT; exit 0' INT; : > \"$0\"; while :; do sleep 0.05; done"
        for number, name in ((signal.SIGTERM, b"got-TERM"), (signal.SIGINT, b"got-INT")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                ready = Path(folder, "ready")
                done = self._run_and_signal(number, ready, ["sh", "-c", script, str(ready)])
                self.assertIn(name, done.output.split())
                self.assertEqual(done.exit_code, 128 + number)

    def test_a_signal_to_the_caller_ends_the_command_and_its_children(self) -> None:
        child = (
            "import sys, time\n"
            "while True:\n"
            "    with open(sys.argv[1], 'a') as stream:\n"
            "        stream.write('.')\n"
            "    time.sleep(0.02)\n"
        )
        parent = (
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])\n"
            "time.sleep(60)\n"
        )
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            pulse = Path(folder, "pulse")
            argv = [sys.executable, "-c", parent, child, str(pulse)]
            started = time.monotonic()
            done = self._run_and_signal(signal.SIGTERM, pulse, argv)
            self.assertLess(time.monotonic() - started, 40.0)
            self.assertEqual(done.exit_code, 128 + signal.SIGTERM)
            size = pulse.stat().st_size
            time.sleep(0.5)
            self.assertEqual(pulse.stat().st_size, size)

    @staticmethod
    def _run_and_signal(number: signal.Signals, ready: Path, argv: list[str]) -> Completed:
        """Run `argv` and signal this process once the file `ready` exists and the signal is being forwarded."""
        before = signal.getsignal(number)

        def send() -> None:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if ready.exists() and signal.getsignal(number) is not before:
                    signal.raise_signal(number)
                    return
                time.sleep(0.01)

        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        done = run_command(argv)
        sender.join()
        return done


class CommandLineTest(TemporaryHome):
    def run_main(self, *argv: str, stdin: bytes = b"") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--log-dir", str(self.root), *argv], self.environ, io.BytesIO(stdin))
        return code, out.getvalue(), err.getvalue()

    def test_short_command_output_is_printed_as_is_with_the_exit_code_of_the_command(self) -> None:
        code, out, _ = self.run_main("--", "sh", "-c", "echo a; echo b; echo c; exit 42")
        self.assertEqual((code, out), (42, "a\nb\nc\n"))
        self.assertEqual(self.full_outputs(), [])

    def test_long_command_output_is_summarized_and_the_label_defaults_to_the_command_name(self) -> None:
        code, out, _ = self.run_main(
            "--scope", "demo", "--", "sh", "-c", "seq 1 300; echo error: late >&2; exit 7"
        )
        self.assertEqual(code, 7)
        self.assertIn("exit=7 | 301 lines", out)
        self.assertTrue(out.endswith("\n"))
        (log,) = self.full_outputs()
        self.assertTrue(log.name.endswith("-sh-" + log.name.split("-")[-1]), log.name)
        self.assertEqual(log.parent.name, "demo")

    def test_pipe_mode_uses_the_given_exit_code_and_a_tee_before_it_keeps_the_whole_proof(self) -> None:
        text = numbered(300, {150: "error: boom"})
        proof = self.home / "proof.txt"
        proof.write_text(text)
        code, out, _ = self.run_main("--stdin", "--exit-code", "1", "--scope", "demo", stdin=text.encode())
        self.assertEqual(code, 1)
        self.assertIn("L150: error: boom", out)
        self.assertEqual(proof.read_text(), text)
        self.assertEqual(self.full_outputs()[0].parent.name, "demo")

    def test_json_output_has_every_field_and_leaves_no_temporary_file(self) -> None:
        target = self.home / "out" / "result.json"
        self.run_main(
            "--stdin",
            "--exit-code",
            "1",
            "--json-output",
            str(target),
            stdin=numbered(300, {150: "error: boom"}).encode(),
        )
        record = json.loads(target.read_text())
        self.assertEqual(
            sorted(record),
            [
                "earlier_occurrences",
                "errors_in_omitted",
                "errors_shown",
                "exit_code",
                "log_path",
                "shortened",
                "text",
                "total_bytes",
                "total_lines",
                "warnings",
            ],
        )
        self.assertTrue(record["shortened"])
        self.assertEqual([p.name for p in target.parent.iterdir()], ["result.json"])

    def test_unwritable_json_output_still_shows_the_output_and_keeps_the_exit_code(self) -> None:
        target = self.home / "taken"
        target.mkdir()
        code, out, err = self.run_main("--json-output", str(target), "--", "sh", "-c", "echo shown; exit 5")
        self.assertEqual((code, out), (5, "shown\n"))
        self.assertIn("could not write", err)

    def test_raw_flag_prints_everything_as_valid_json(self) -> None:
        payload = json.dumps({"items": list(range(300))}, indent=1)
        code, out, _ = self.run_main("--raw", "--stdin", stdin=payload.encode())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"items": list(range(300))})
        self.assertEqual(self.full_outputs(), [])

    def test_limit_flags_change_the_summary(self) -> None:
        _, out, _ = self.run_main(
            "--stdin",
            "--max-lines",
            "10",
            "--head-lines",
            "2",
            "--tail-lines",
            "2",
            stdin=numbered(30).encode(),
        )
        self.assertIn("step 2 done", out)
        self.assertNotIn("step 5 done", out)
        self.assertIn("... 26 lines omitted (L3-L28)", out)

    def test_bad_limit_exits_2_and_says_which_one(self) -> None:
        code, _, err = self.run_main("--stdin", "--max-bytes", "0", stdin=b"x")
        self.assertEqual(code, 2)
        self.assertIn("max_bytes", err)

    def test_warnings_go_to_the_error_stream_not_to_the_output(self) -> None:
        blocker = self.home / "blocker"
        blocker.write_text("file")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            main(
                ["--log-dir", str(blocker / "x"), "--stdin"], self.environ, io.BytesIO(numbered(300).encode())
            )
        self.assertEqual(out.getvalue(), numbered(300))
        self.assertIn("could not save", err.getvalue())

    @unittest.skipIf(sys.platform == "win32", "reason: Windows sends no SIGTERM between processes")
    def test_stopping_the_caller_stops_the_command_and_its_children(self) -> None:
        pid_file = self.home / "child.pid"
        script = f"sleep 60 & echo $! > {pid_file}; wait"
        code = f"import sys; from astronous.observability.output_digest.cli import main; sys.exit(main(['--', 'sh', '-c', {script!r}]))"
        environ = {**os.environ, "PYTHONPATH": str(SRC), **self.environ}
        caller = subprocess.Popen([sys.executable, "-c", code], env=environ)
        child = self.wait_for_pid(pid_file)
        caller.send_signal(signal.SIGTERM)
        self.assertEqual(caller.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertTrue(
            self.wait_until(lambda: not self.is_running(child)), "the child of the command is still running"
        )

    @unittest.skipIf(sys.platform == "win32", "reason: Windows sends no SIGTERM between processes")
    def test_forwarded_sigterm_still_exits_143_when_child_traps_sigterm_and_exits_zero(self) -> None:
        ready = self.home / "ready.pid"
        script = f'trap "exit 0" TERM; echo $$ > {ready}; sleep 60 & wait'
        code = f"import sys; from astronous.observability.output_digest.cli import main; sys.exit(main(['--', 'sh', '-c', {script!r}]))"
        environ = {**os.environ, "PYTHONPATH": str(SRC), **self.environ}
        caller = subprocess.Popen([sys.executable, "-c", code], env=environ)
        self.wait_for_pid(ready)
        caller.send_signal(signal.SIGTERM)
        self.assertEqual(caller.wait(timeout=10), 128 + signal.SIGTERM)

    def test_piped_stdin_works_without_flag_and_interactive_stdin_requires_command(self) -> None:
        code, out, _ = self.run_main(stdin=b"piped\n")
        self.assertEqual((code, out), (0, "piped\n"))
        fake_tty = io.StringIO()
        fake_tty.isatty = lambda: True  # type: ignore[method-assign]
        with (
            contextlib.redirect_stderr(io.StringIO()),
            mock.patch.object(sys, "stdin", fake_tty),
            self.assertRaises(SystemExit) as raised,
        ):
            main(["--log-dir", str(self.root)], self.environ, stdin=None)
        self.assertEqual(raised.exception.code, 2)

    @staticmethod
    def wait_until(condition: Any, seconds: float = 5.0) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False

    def wait_for_pid(self, path: Path) -> int:
        self.assertTrue(
            self.wait_until(lambda: path.exists() and path.read_text().strip() != ""), "command did not start"
        )
        return int(path.read_text())

    @staticmethod
    def is_running(pid: int) -> bool:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except FileNotFoundError:
            return False
        return state != "Z"


class RobustnessTest(TemporaryHome):
    def test_tail_parser_keeps_a_record_whose_text_holds_a_unicode_line_separator(self) -> None:
        line = history.Record(NOW, "a\u2028b", "t", 1, 1, 1, 1, "sig", None).to_line()
        (record,) = history.parse_tail(line.encode() + b"\n")
        self.assertEqual(record["name"], "a\u2028b")

    def test_unshortened_notice_adds_no_blank_line_for_empty_output(self) -> None:
        self.assertEqual(history.with_notice("", "NOTICE", shortened=False), "NOTICE\n")
        self.assertEqual(history.with_notice("boom", "NOTICE", shortened=False), "boom\nNOTICE\n")

    def test_file_the_system_cannot_execute_exits_126_instead_of_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "no-interpreter"
            script.write_bytes(b"\x00\x01\x02 not a program\n")
            script.chmod(0o755)
            done = run_command([str(script)])
        self.assertEqual(done.exit_code, 126)
        self.assertIn(b"cannot execute", done.output)

    def test_traceback_crossing_head_boundary_keeps_its_exception_line(self) -> None:
        lines = [
            *(f"step {n} ok" for n in range(1, 25)),
            "Traceback (most recent call last):",
            "  File 'app.py', line 9, in main",
            "    run()",
            "RuntimeError: database corrupted",
            *(f"step {n} ok" for n in range(29, 201)),
        ]
        result = self.run_digest("\n".join(lines) + "\n", Request(exit_code=1))
        self.assertTrue(result.shortened)
        self.assertIn("RuntimeError: database corrupted", result.text)

    def test_repeated_notice_stays_within_the_summary_byte_limit(self) -> None:
        self.settings = self.settings_with(max_bytes=512, min_summary_bytes=512)
        text = numbered(400, {150: "error: " + "x" * 180})
        first = self.run_digest(text, Request(exit_code=1))
        second = self.run_digest(text, Request(exit_code=1))
        self.assertIn("REPEATED", second.text)
        self.assertLessEqual(len(first.text.encode()), 512)
        self.assertLessEqual(len(second.text.encode()), 512)

    def test_future_index_record_is_not_flagged_as_repeated_when_clock_goes_back(self) -> None:
        self.now = NOW + 3600
        self.run_digest("error: transient\n", Request(exit_code=1))
        self.now = NOW
        result = self.run_digest("error: transient\n", Request(exit_code=1))
        self.assertEqual(result.earlier_occurrences, 0)
        self.assertNotIn("REPEATED", result.text)


if __name__ == "__main__":
    unittest.main()

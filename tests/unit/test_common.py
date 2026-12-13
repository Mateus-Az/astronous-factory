"""Behavior of the shared kernel."""

import contextlib
import random
import tempfile
import threading
import unittest
from pathlib import Path

from astronous.common import files, paths
from astronous.common.errors import ConfigError, StateError


class FilesTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_json_round_trip_leaves_no_temporary_file(self) -> None:
        target = self.root / "deep" / "state.json"
        files.write_json(target, {"b": 1, "a": "é"})
        self.assertEqual(files.read_json(target), {"a": "é", "b": 1})
        self.assertEqual([item.name for item in target.parent.iterdir()], ["state.json"])

    def test_missing_file_returns_default(self) -> None:
        self.assertEqual(files.read_json(self.root / "none.json", {}), {})

    def test_corrupt_state_is_never_read_as_empty(self) -> None:
        target = self.root / "state.json"
        target.write_text('{"a": ')
        with self.assertRaises(StateError):
            files.read_json(target, {})

    def test_invalid_yaml_names_the_file(self) -> None:
        target = self.root / "config.yaml"
        target.write_text("a: [1")
        with self.assertRaisesRegex(ConfigError, "config.yaml"):
            files.read_yaml(target)

    def test_concurrent_appends_keep_whole_lines(self) -> None:
        journal = self.root / "journal"
        line = "x" * 5000
        threads = [threading.Thread(target=files.append_line, args=(journal, line)) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(journal.read_text().splitlines(), [line] * 20)

    def test_yaml_rejects_repeated_keys_with_file_and_line(self) -> None:
        target = self.root / "dup.yaml"
        target.write_text("first: 1\nsecond: 2\nfirst: 3\n", encoding="utf-8")
        with self.assertRaises(ConfigError) as raised:
            files.read_yaml(target)
        self.assertIn("dup.yaml", str(raised.exception))
        self.assertIn("3", str(raised.exception))

    def test_yaml_rejects_deep_nesting_invalid_utf8_and_a_directory(self) -> None:
        deep = self.root / "deep.yaml"
        deep.write_text("[" * 500 + "1" + "]" * 500, encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "deep.yaml"):
            files.read_yaml(deep)

        bad_utf8 = self.root / "bad.yaml"
        bad_utf8.write_bytes(b"key: \xff\xfe\n")
        with self.assertRaisesRegex(ConfigError, "bad.yaml"):
            files.read_yaml(bad_utf8)

        with self.assertRaisesRegex(ConfigError, str(self.root.name)):
            files.read_yaml(self.root)

    def test_json_rejects_nan_repeated_keys_and_invalid_utf8(self) -> None:
        for payload in ('{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}', '{"a": 1, "a": 2}'):
            target = self.root / "bad.json"
            target.write_text(payload, encoding="utf-8")
            with self.assertRaisesRegex(StateError, "bad.json", msg=payload):
                files.read_json(target)

        bad_line = self.root / "line.json"
        bad_line.write_text('{\n  "a": 1,\n  "b": bad\n}\n', encoding="utf-8")
        with self.assertRaises(StateError) as raised:
            files.read_json(bad_line)
        self.assertIn("line 3", str(raised.exception))

        bad_utf8 = self.root / "utf8.json"
        bad_utf8.write_bytes(b'{"a": "\xff"}')
        with self.assertRaisesRegex(StateError, "utf8.json"):
            files.read_json(bad_utf8)

        quoted_braces = self.root / "quoted.json"
        quoted_braces.write_text('{"text": "\\"' + "{" * 100 + '\\\\"}', encoding="utf-8")
        self.assertEqual(files.read_json(quoted_braces), {"text": '"' + "{" * 100 + "\\"})

    def test_write_json_rejects_nan_and_keeps_last_good_file(self) -> None:
        target = self.root / "state.json"
        files.write_json(target, {"ok": 1})
        with self.assertRaises(StateError):
            files.write_json(target, {"bad": float("nan")})
        self.assertEqual(files.read_json(target), {"ok": 1})

    def test_seeded_hostile_bytes_never_escape_as_unexpected_errors(self) -> None:
        rng = random.Random(20261212)
        fragments = [
            b"{",
            b"}",
            b"[",
            b"]",
            b":",
            b"\n",
            b"a: 1\na: 2\n",
            b"\xff\xfe",
            b"\x00\x1b[31m",
            b"&a [1, *a]",
            b"NaN",
            b"1" * 5000,
        ]
        for index in range(40):
            sample = b"".join(rng.choices(fragments, k=rng.randint(1, 25)))
            target = self.root / f"fuzz_{index}.dat"
            target.write_bytes(sample)
            with contextlib.suppress(ConfigError):
                files.read_yaml(target)
            with contextlib.suppress(StateError):
                files.read_json(target)


class PathsTest(unittest.TestCase):
    def test_environment_overrides_home(self) -> None:
        self.assertEqual(
            paths.config_path("engine", {"ASTRONOUS_HOME": "/data"}), Path("/data/config/engine.yaml")
        )


if __name__ == "__main__":
    unittest.main()

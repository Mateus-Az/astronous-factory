"""Behavior of the shared kernel."""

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


class PathsTest(unittest.TestCase):
    def test_environment_overrides_home(self) -> None:
        self.assertEqual(
            paths.config_path("engine", {"ASTRONOUS_HOME": "/data"}), Path("/data/config/engine.yaml")
        )


if __name__ == "__main__":
    unittest.main()

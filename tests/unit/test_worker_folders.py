"""The folder of a finished job leaves the disk, with everything its tools locked."""

import tempfile
import unittest
from pathlib import Path

from astronous.worker.folders import JobFolders


class RemovalTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folders = JobFolders(Path(folder.name))
        self.job = self.folders.create({"key": "k", "token": "t", "spec": {"subject": "request/one"}})

    def test_a_file_nobody_may_write_does_not_keep_the_folder(self) -> None:
        # Git writes every object like this, and Windows refuses to remove such a file.
        stored = self.job.path / "tree" / "object"
        stored.parent.mkdir()
        stored.write_text("content", encoding="utf-8")
        stored.chmod(0o444)
        self.folders.close(self.job)
        self.assertFalse(self.job.path.exists())
        self.assertEqual(self.folders.leftovers(), {})


if __name__ == "__main__":
    unittest.main()

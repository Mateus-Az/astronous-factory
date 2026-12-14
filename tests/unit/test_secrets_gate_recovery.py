"""Waiver publication during an interrupted or competing update."""

import os
import select
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from astronous.common.files import write_text
from astronous.safety.secrets_gate import waivers
from tests.support.recovery import crash_each, together

TODAY = date(2030, 1, 1)


def add(root: Path, name: str = "one") -> None:
    raw = {"path": name, "fingerprint": "a" * 12, "reason": "fixture", "owner": "team", "expires": TODAY}
    waivers.add_waiver(root / "waivers.yaml", raw, TODAY, 1)


class WaiverRecoveryTest(unittest.TestCase):
    def test_interrupted_add_preserves_existing_waiver(self) -> None:
        def restart(root: Path) -> None:
            add(root)
            stored = waivers.load_waivers(root / "waivers.yaml", TODAY, 1)
            self.assertEqual(sorted(item.path for item in stored), ["one", "two"])

        crash_each(add, restart, lambda root: add(root, "two"))

    def test_overlapping_additions_keep_both_waivers(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            start, ready = os.pipe()
            finished, done = os.pipe()
            for descriptor in (start, ready, finished, done):
                self.addCleanup(os.close, descriptor)

            def compete() -> None:
                os.read(start, 1)
                add(root, "two")
                os.write(done, b"x")

            def overlap(path: Path, text: str) -> None:
                os.write(ready, b"x")
                select.select([finished], [], [], 0.3)
                write_text(path, text)

            def first() -> None:
                with patch.object(waivers, "write_text", overlap):
                    add(root)

            together(compete, first)
            stored = waivers.load_waivers(root / "waivers.yaml", TODAY, 1)
            self.assertEqual(sorted(item.path for item in stored), ["one", "two"])

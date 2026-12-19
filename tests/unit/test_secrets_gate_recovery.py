"""Waiver publication during an interrupted or competing update."""

import errno
import os
import select
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from astronous.common.files import write_text
from astronous.safety.secrets_gate import waivers
from tests.support.recovery import crash_each, together

TODAY = date(2030, 1, 1)

_WIN_CRASH_SCRIPT = """
import io, os, sys
from datetime import date
from pathlib import Path
from astronous.safety.secrets_gate import waivers

root = Path(sys.argv[1])
remaining = int(sys.argv[2])
disk = {"write", "fsync", "rename", "replace", "unlink"}

def profile(frame, event, call):
    global remaining
    if event != "c_return":
        return
    name, owner = getattr(call, "__name__", ""), getattr(call, "__self__", None)
    hit = (owner is sys.modules[os.name] and name in disk) or (
        isinstance(owner, io.IOBase) and not isinstance(owner, (io.StringIO, io.BytesIO)) and name in {"write", "flush"}
    )
    if hit:
        remaining -= 1
        if remaining == 0:
            os._exit(99)

sys.setprofile(profile)
raw = {"path": "one", "fingerprint": "a" * 12, "reason": "fixture", "owner": "team", "expires": date(2030, 1, 1)}
waivers.add_waiver(root / "waivers.yaml", raw, date(2030, 1, 1), 1)
sys.setprofile(None)
"""

_WIN_COMPETE_SCRIPT = """
import sys, time
from datetime import date
from pathlib import Path
from astronous.safety.secrets_gate import waivers

root = Path(sys.argv[1])
print("ready", flush=True)
raw = {"path": "two", "fingerprint": "a" * 12, "reason": "fixture", "owner": "team", "expires": date(2030, 1, 1)}
waivers.add_waiver(root / "waivers.yaml", raw, date(2030, 1, 1), 1)
"""


def add(root: Path, name: str = "one") -> None:
    raw = {"path": name, "fingerprint": "a" * 12, "reason": "fixture", "owner": "team", "expires": TODAY}
    waivers.add_waiver(root / "waivers.yaml", raw, TODAY, 1)


class WaiverRecoveryTest(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "reason: uses POSIX fork-based crash injection")
    def test_interrupted_add_preserves_existing_waiver(self) -> None:
        def restart(root: Path) -> None:
            add(root)
            stored = waivers.load_waivers(root / "waivers.yaml", TODAY, 1)
            self.assertEqual(sorted(item.path for item in stored), ["one", "two"])

        crash_each(add, restart, lambda root: add(root, "two"))

    @unittest.skipIf(sys.platform == "win32", "reason: uses POSIX fork and select on pipes")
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

    @unittest.skipUnless(sys.platform == "win32", "reason: Windows subprocess crash recovery test")
    def test_interrupted_add_preserves_existing_waiver_on_windows(self) -> None:
        for point in range(1, 32):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                add(root, "two")
                done = subprocess.run(
                    [sys.executable, "-c", _WIN_CRASH_SCRIPT, str(root), str(point)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
                self.assertIn(done.returncode, (0, 99), done.stderr)
                add(root, "one")
                stored = waivers.load_waivers(root / "waivers.yaml", TODAY, 1)
                self.assertEqual(sorted(item.path for item in stored), ["one", "two"])
                if done.returncode == 0:
                    break

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            add(root, "two")
            with (
                patch.object(waivers, "write_text", side_effect=OSError(errno.ENOSPC, "disk full")),
                self.assertRaises(OSError),
            ):
                add(root, "one")
            add(root, "one")
            stored = waivers.load_waivers(root / "waivers.yaml", TODAY, 1)
            self.assertEqual(sorted(item.path for item in stored), ["one", "two"])

    @unittest.skipUnless(sys.platform == "win32", "reason: Windows subprocess lock contention test")
    def test_overlapping_additions_keep_both_waivers_on_windows(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = subprocess.Popen(
                [sys.executable, "-c", _WIN_COMPETE_SCRIPT, str(root)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                assert child.stdout is not None
                self.assertEqual(child.stdout.readline().strip(), "ready")
                add(root, "one")
                _, stderr = child.communicate(timeout=30)
                self.assertEqual(child.returncode, 0, stderr)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
            stored = waivers.load_waivers(root / "waivers.yaml", TODAY, 1)
            self.assertEqual(sorted(item.path for item in stored), ["one", "two"])

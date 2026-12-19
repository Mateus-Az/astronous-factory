import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from astronous.common.locks import lock, try_lock, unlock

_HOLD = """
import sys, time
from pathlib import Path
from astronous.common.locks import lock
stream = Path(sys.argv[1]).open("a")
lock(stream)
print("held", flush=True)
time.sleep(60)
"""


class LocksTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "lock")

    def test_a_second_holder_is_refused_until_the_first_lets_go(self) -> None:
        with self.path.open("a") as first, self.path.open("a") as second:
            lock(first)
            with self.assertRaises(BlockingIOError):
                try_lock(second)
            unlock(first)
            try_lock(second)

    def test_the_content_stays_readable_while_it_is_locked(self) -> None:
        self.path.write_text("kept", encoding="utf-8")
        with self.path.open("a") as holder:
            lock(holder)
            self.assertEqual(self.path.read_text(encoding="utf-8"), "kept")

    def test_the_system_releases_the_lock_of_a_killed_process(self) -> None:
        with subprocess.Popen(
            [sys.executable, "-c", _HOLD, str(self.path)], stdout=subprocess.PIPE
        ) as holder:
            assert holder.stdout is not None
            self.assertEqual(holder.stdout.readline().strip(), b"held")
            with self.path.open("a") as stream:
                with self.assertRaises(BlockingIOError):
                    try_lock(stream)
                holder.kill()
                holder.wait()
                lock(stream)


if __name__ == "__main__":
    unittest.main()

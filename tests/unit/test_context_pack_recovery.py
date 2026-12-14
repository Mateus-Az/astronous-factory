"""An interrupted rebuild cannot lend its old manifest to newly published markdown."""

import hashlib
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from astronous.common.errors import StateError
from astronous.common.files import read_json
from astronous.planning.context_pack import (
    PackRequest,
    Runtime,
    build_pack,
    build_settings,
    pack_delta,
    pack_status,
)
from tests.support.recovery import crash_each, together


class PackRecoveryTest(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "crash_each uses os.fork")
    def test_mixed_pack_cannot_be_fresh_or_consume_a_delta(self) -> None:
        settings = build_settings()

        def runtime(root: Path) -> Runtime:
            return Runtime(root, root, 100, lambda workspace, arguments: None)

        def prepare(root: Path) -> None:
            (root / "tasks.yaml").write_text("tasks: [{id: one, title: First}]")
            build_pack(PackRequest("one"), settings, runtime(root))
            (root / "tasks.yaml").write_text("tasks: [{id: one, title: Second}]")

        def rebuild(root: Path) -> None:
            build_pack(PackRequest("one"), settings, runtime(root))

        def restart(root: Path) -> None:
            folder = root / "context"
            digest = hashlib.sha256((folder / "one.md").read_bytes()).hexdigest()[:16]
            if read_json(folder / "one.json")["fingerprint"] != digest:
                for read in (pack_status, pack_delta):
                    with self.assertRaises(StateError):
                        read("one", settings, runtime(root))
            rebuild(root)
            self.assertTrue(pack_status("one", settings, runtime(root))["fresh"])

        crash_each(rebuild, restart, prepare)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prepare(root)
            together(lambda: rebuild(root), lambda: pack_delta("one", settings, runtime(root)))
            self.assertTrue(pack_status("one", settings, runtime(root))["fresh"])

    def test_mismatched_markdown_is_refused_until_rebuilt_and_concurrent_reads_succeed(self) -> None:
        settings = build_settings()

        def runtime(root: Path) -> Runtime:
            return Runtime(root, root, 100, lambda workspace, arguments: None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tasks.yaml").write_text("tasks: [{id: one, title: First}]", encoding="utf-8")
            build_pack(PackRequest("one"), settings, runtime(root))
            (root / "context" / "one.md").write_text("newer markdown without manifest\n", encoding="utf-8")
            for read in (pack_status, pack_delta):
                with self.assertRaises(StateError):
                    read("one", settings, runtime(root))
            build_pack(PackRequest("one"), settings, runtime(root))
            self.assertTrue(pack_status("one", settings, runtime(root))["fresh"])
            errors: list[BaseException] = []

            def run(action: object) -> None:
                try:
                    if action == "rebuild":
                        build_pack(PackRequest("one"), settings, runtime(root))
                    else:
                        pack_delta("one", settings, runtime(root))
                except BaseException as error:
                    errors.append(error)

            threads = [
                threading.Thread(target=run, args=("rebuild",)),
                threading.Thread(target=run, args=("delta",)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual([], errors)
            self.assertTrue(pack_status("one", settings, runtime(root))["fresh"])

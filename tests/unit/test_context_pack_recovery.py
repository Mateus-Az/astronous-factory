"""An interrupted rebuild cannot lend its old manifest to newly published markdown."""

import hashlib
import tempfile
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

"""Check atomic output publication against the bytes of a successful retry."""

import argparse
import errno
import io
import os
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest.mock import patch

from astronous.common.files import write_json
from astronous.observability.metrics import cli as metrics
from astronous.observability.output_digest.store import write_replacing
from astronous.quality.collision import cli as collision
from astronous.quality.precheck import cli as precheck
from astronous.quality.precheck.model import Outcome, Verdict
from astronous.quality.roles import command as roles
from astronous.quality.visual_check import cli as visual
from astronous.safety.secrets_gate.gate import Gate
from astronous.safety.secrets_gate.runner import check_log
from astronous.safety.secrets_gate.settings import load_settings
from tests.support.recovery import crash_each, together

PREVIOUS = b'{"previous": true}\n'


class ReportRecoveryTest(unittest.TestCase):
    def check_publication(self, writer: Callable[[Path], object]) -> None:
        def prepare(root: Path) -> None:
            (root / "input").write_text("{}")
            (root / "summary.json").write_bytes(PREVIOUS)

        def publish(root: Path) -> None:
            with (
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
                patch.dict(os.environ, ASTRONOUS_HOME=str(root)),
            ):
                writer(root / "summary.json")

        def restart(root: Path) -> None:
            path = root / "summary.json"
            before = path.read_bytes()
            publish(root)
            complete = path.read_bytes()
            self.assertNotEqual(complete, PREVIOUS)
            self.assertIn(before, (PREVIOUS, complete))

        crash_each(publish, restart, prepare)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prepare(root)
            for operation, code in (("os.fsync", errno.ENOSPC), ("os.replace", errno.EROFS)):
                with patch(operation, side_effect=OSError(code, os.strerror(code))) as fault:
                    try:
                        publish(root)
                    except OSError as error:
                        self.assertEqual(error.errno, code)
                    fault.assert_called_once()
                    self.assertEqual((root / "summary.json").read_bytes(), PREVIOUS)
            together(lambda: publish(root), lambda: publish(root))
            self.assertNotEqual((root / "summary.json").read_bytes(), PREVIOUS)
            restart(root)

    def test_common_json(self) -> None:
        self.check_publication(lambda path: write_json(path, {"new": True}))

    def test_output_digest_log(self) -> None:
        self.check_publication(lambda path: write_replacing(path, b"complete output"))

    def test_metrics_summary(self) -> None:
        self.check_publication(
            lambda path: metrics.main(["summary", "--root", str(path.parent), "--now", "100"])
        )

    def test_precheck_verdict(self) -> None:
        verdict = Verdict(Outcome.REJECTED, "missing evidence")
        self.check_publication(
            lambda path: precheck._store(verdict, argparse.Namespace(worktree="tree", output=path), {})
        )

    def test_collision_report(self) -> None:
        def scan(path: Path) -> None:
            with patch.object(collision, "report_file", return_value=path):
                collision.main(["scan", "--branches", str(path.parent / "input")])

        self.check_publication(scan)

    def test_roles_report(self) -> None:
        self.check_publication(lambda path: roles.main(["--output", str(path), "list"]))

    def test_visual_capture_plan(self) -> None:
        self.check_publication(
            lambda path: visual.main(
                ["plan", "--batch", "one", "--out", str(path), "--all-on-file", str(path.parent / "input")]
            )
        )

    def test_masked_log(self) -> None:
        gate = Gate(load_settings(), (), date(2030, 1, 1))
        self.check_publication(lambda path: check_log(gate, io.StringIO("one\ntwo\n"), "test", path))

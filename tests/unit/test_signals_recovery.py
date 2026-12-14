"""Exercise the boundary between the signals outbox and ledger."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from astronous.common.errors import StateError
from astronous.observability.signals.facts import Batch
from astronous.observability.signals.model import Fact
from astronous.observability.signals.service import ingest
from astronous.observability.signals.settings import load_settings
from astronous.observability.signals.store import Layout, load
from tests.support.recovery import crash_each, together


class SignalsRecoveryTest(unittest.TestCase):
    def test_retry_can_fill_the_ledger_with_a_full_outbox(self) -> None:
        fact = Fact("shop", "report", "one", "slow", "", "high", 100, 1, False)
        batch = Batch((fact,), 0, ())

        def send(root: Path) -> None:
            settings = load_settings({"ASTRONOUS_HOME": str(root)}, {"outbox_max_files": 1})
            ingest(settings, Layout(root), [batch], 100)

        def restart(root: Path) -> None:
            layout = Layout(root)
            if not load(layout).cases:
                send(root)
            case = load(layout).cases[fact.cause]
            self.assertEqual(case.occurrences, 1)
            self.assertEqual(list(layout.outbox.glob("*.json")), [layout.outbox / f"{case.request_id}.json"])
            settings = load_settings({"ASTRONOUS_HOME": str(root)}, {"outbox_max_files": 1})
            with self.assertRaises(StateError):
                ingest(settings, layout, [Batch((replace(fact, key="two"),), 0, ())], 100)

        crash_each(send, restart)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            layout = Layout(root)
            settings = load_settings({"ASTRONOUS_HOME": str(root)}, {"outbox_max_files": 2})
            other = replace(fact, key="two", time=90)
            together(
                lambda: ingest(settings, layout, [batch], 100),
                lambda: ingest(settings, layout, [Batch((other,), 0, ())], 90),
            )
            self.assertEqual(set(load(layout).cases), {fact.cause, other.cause})
            self.assertEqual(len(list(layout.outbox.glob("*.json"))), 2)

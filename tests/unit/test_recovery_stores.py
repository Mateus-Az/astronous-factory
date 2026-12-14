"""Replay local storage operations with fresh stores and a clock that moves back."""

import hashlib
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from astronous.adapters import command, steps
from astronous.adapters.model import Assignment, Step
from astronous.common.files import read_json
from astronous.coordinator.blobs import BlobStore
from astronous.interface.panel.sessions import Session, Sessions
from astronous.knowledge.messaging import Draft, MessageStore, Messenger, load_settings
from astronous.quality.evaluation.trees import Tree
from astronous.quality.merge_train.model import Batch, BatchState, LedgerEntry, Track
from astronous.quality.merge_train.store import Store
from astronous.routing.machines import MachineRouter, ReservationRequest
from astronous.routing.machines.settings import parse_catalog
from astronous.routing.model_policy.history import Outcome, append_outcome, read_history
from astronous.routing.usage.model import Reading
from astronous.routing.usage.store import UsageStore
from astronous.safety.cleanup.owners import Register, RemoteWork
from astronous.safety.guard.store import append_records, read_recent_records
from astronous.safety.loop_guard.store import StateStore
from tests.support.recovery import crash_each, together


class StoreRecoveryTest(unittest.TestCase):
    def test_evidence_upload_has_one_complete_copy(self) -> None:
        data = b"a" * (2**20 + 1)
        digest = hashlib.sha256(data).hexdigest()

        def upload(root: Path) -> bool:
            return BlobStore(root).save(digest, io.BytesIO(data), len(data))

        def restart(root: Path) -> None:
            known = BlobStore(root).has(digest)
            self.assertEqual(upload(root), not known)
            self.assertEqual((root / digest).read_bytes(), data)
            self.assertFalse(upload(root))

        crash_each(upload, restart)

    def test_repeated_message_generation_has_one_delivery_and_confirmation(self) -> None:
        settings = load_settings()
        draft = Draft("reader", "writer", "wait", subject="one", generation="one", requires_confirmation=True)

        def deliver(root: Path) -> None:
            messenger = Messenger(MessageStore(root), settings, lambda: 100, lambda: "first")
            message = messenger.send(draft).message
            messenger.read("reader")
            messenger.confirm(message.id, "reader", "seen")

        def restart(root: Path) -> None:
            store = MessageStore(root)
            messenger = Messenger(store, settings, lambda: 90, lambda: "retry")
            message = messenger.send(draft).message
            self.assertEqual(store.inbox("reader"), [message])
            receipt = store.receipt(message.id, "reader")
            reader = Messenger(store, settings, lambda: 101)
            self.assertEqual(len(reader.read("reader").messages), int(receipt.delivered_at is None))
            reader.confirm(message.id, "reader", "seen")
            self.assertEqual(reader.read("reader").messages, ())
            self.assertEqual(reader.blocking("reader"), [])

        crash_each(deliver, restart)

    def test_link_and_session_change_together(self) -> None:
        def sessions(root: Path) -> Sessions:
            tokens = iter(["cookie", "key"])
            return Sessions(root / "sessions.json", 600, lambda: 90, lambda: next(tokens))

        def issue(root: Path) -> None:
            Sessions(root / "sessions.json", 600, lambda: 100, lambda: "link").issue_link()

        def restart(root: Path) -> None:
            store = sessions(root)
            accepted = store.accepts(Session("cookie", "key"))
            self.assertEqual(store.enter("link") is None, accepted)
            self.assertIsNone(store.enter("link"))
            self.assertTrue(sessions(root).accepts(Session("cookie", "key")))

        crash_each(lambda root: sessions(root).enter("link"), restart, issue)

    def test_batch_close_preserves_the_branch_ledger(self) -> None:
        batch = Batch(1, Track.STANDARD, 1, BatchState.READY, "base")
        outcomes = {"work": LedgerEntry(landed_commit="one")}

        def close(root: Path) -> None:
            Store(root, lambda: 90).close(replace(batch, state=BatchState.LANDED), outcomes)

        def restart(root: Path) -> None:
            store = Store(root, lambda: 80)
            if store.live():
                close(root)
            self.assertEqual(store.live(), ())
            self.assertEqual(store.get(1).state, BatchState.LANDED)
            self.assertEqual(store.ledger(), outcomes)
            self.assertEqual(store.next_number(), 2)

        crash_each(close, restart, lambda root: Store(root, lambda: 100).save(batch))

    def test_a_single_slot_has_one_owner_after_restart_or_contention(self) -> None:
        machine = {"id": "machine-a", "host": "machine-a", "cpu_slots": 1, "work": ["test"]}
        catalog = parse_catalog({"work_kinds": {"test": {}}, "machines": [machine]}, "test")
        request = ReservationRequest("machine-a", "test", "work", 1, 10)

        def reserve(root: Path) -> None:
            MachineRouter(root, catalog, lambda: 100).reserve(request)

        def restart(root: Path) -> None:
            router = MachineRouter(root, catalog, lambda: 90)
            router.reserve(request)
            self.assertEqual([item.owner for item in router.reservations()], ["work"])

        crash_each(reserve, restart)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            together(lambda: reserve(root), lambda: reserve(root))
            self.assertEqual(len(MachineRouter(root, catalog).reservations()), 1)

    def test_retry_does_not_duplicate_registered_work(self) -> None:
        work = RemoteWork("one", "machine-a", "task", 1, 10, 2, 20, "test", "work", 100, 60)

        def restart(root: Path) -> None:
            Register(root).add(work)
            self.assertEqual(Register(root).all(), [work])

        crash_each(lambda root: Register(root).add(work), restart)

    def test_usage_readings_survive_replacement(self) -> None:
        first = Reading(100, "provider", "account-a", "week", 20, None, "sample")
        readings = [first, replace(first, read_at=90, used_pct=30)]

        def restart(root: Path) -> None:
            self.assertIn(UsageStore(root).load_readings(), ([first], readings))
            UsageStore(root).save_readings(readings)
            self.assertEqual(UsageStore(root).load_readings(), readings)

        crash_each(
            lambda root: UsageStore(root).save_readings(readings),
            restart,
            lambda root: UsageStore(root).save_readings([first]),
        )

    def test_history_counts_a_task_once(self) -> None:
        outcome = Outcome("task", "role", "provider", "model", "effort", True, "one")

        def restart(root: Path) -> None:
            append_outcome(root / "history", outcome)
            self.assertEqual(read_history(root / "history"), [outcome])

        crash_each(lambda root: append_outcome(root / "history", outcome), restart)

    def test_denial_log_preserves_the_previous_record(self) -> None:
        def record(root: Path, number: int) -> None:
            append_records({"ASTRONOUS_HOME": str(root)}, [{"number": number}])

        def restart(root: Path) -> None:
            records = read_recent_records({"ASTRONOUS_HOME": str(root)})
            self.assertIn(records, ([{"number": 1}], [{"number": 1}, {"number": 2}]))
            if len(records) == 1:
                record(root, 2)
            self.assertEqual(len(read_recent_records({"ASTRONOUS_HOME": str(root)})), 2)

        crash_each(lambda root: record(root, 2), restart, lambda root: record(root, 1))

    def test_cycle_counter_changes_by_one_or_zero(self) -> None:
        def count(root: Path) -> None:
            StateStore(root, lambda: 100).count_cycle("one", "failure", 1)

        def restart(root: Path) -> None:
            store = StateStore(root, lambda: 90)
            if store.cycles("one", 1) == {"failure": 1}:
                count(root)
            self.assertEqual(store.cycles("one", 1), {"failure": 2})

        crash_each(count, restart, count)

    def test_evaluation_tree_can_be_placed_again(self) -> None:
        tree = Tree({"a": "first", "b": "second"})

        def restart(root: Path) -> None:
            tree.place(root)
            self.assertEqual([path.read_text() for path in sorted(root.iterdir())], ["first", "second"])

        crash_each(tree.place, restart)

    def test_adapter_plan_is_complete_before_launch(self) -> None:
        def plan(root: Path) -> None:
            assignment = Assignment(root, steps=(Step("check", ("check",)),))
            with patch.object(command, "launch"):
                command.CommandAdapter({}).start(assignment, root)

        def restart(root: Path) -> None:
            if not (root / steps.PLAN).exists():
                plan(root)
            (item,) = read_json(root / steps.PLAN)
            self.assertEqual(item["command"], ["check"])

        crash_each(plan, restart)

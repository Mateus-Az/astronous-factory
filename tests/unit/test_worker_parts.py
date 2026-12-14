"""The parts of the worker that decide or remember: lease, capacity, spool, facts, messages, supervision."""

import itertools
import random
import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.adapters import Assignment, Cause, Observation
from astronous.adapters.contract import Handle
from astronous.knowledge.messaging import MessageStore, Messenger, load_settings
from astronous.worker.client import Address
from astronous.worker.facts import Fact, FactBoard, RepositoryWatch
from astronous.worker.lease import Lease, load_lease, save_lease
from astronous.worker.mailbox import READER, Mailbox
from astronous.worker.model import Outcome, failed, is_branch_name
from astronous.worker.pauses import Pauses
from astronous.worker.sensors import Sensors, free_capacity, is_below_reserve
from astronous.worker.spool import KEPT_AFTER_ACCEPTED_S, Spool
from astronous.worker.supervise import AbandonedError, Limits, StopSignal, Watch, supervise


class FolderCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 1000.0

    def clock(self) -> float:
        return self.now


class LeaseTest(FolderCase):
    def test_it_counts_from_the_moment_the_request_was_sent(self) -> None:
        lease = Lease().renewed(sent_at=100.0, lease_s=300.0)
        self.assertTrue(lease.is_held(399.9))
        self.assertFalse(lease.is_held(400.0))
        self.assertTrue(lease.is_lost(400.0))

    def test_a_machine_that_never_joined_has_nothing_to_lose(self) -> None:
        self.assertFalse(Lease().is_held(0.0))
        self.assertFalse(Lease().is_lost(0.0))

    def test_a_late_answer_never_shortens_it(self) -> None:
        self.assertEqual(Lease(500.0).renewed(sent_at=100.0, lease_s=300.0), Lease(500.0))

    def test_the_next_worker_continues_it_unless_the_machine_restarted(self) -> None:
        path = self.root / "lease.json"
        save_lease(path, Lease(500.0))
        self.assertEqual(load_lease(path), Lease(500.0))
        path.write_text('{"deadline": 500.0, "boot_id": "another"}')
        self.assertEqual(load_lease(path), Lease())
        path.write_text("")
        self.assertEqual(load_lease(path), Lease())


class CapacityTest(FolderCase):
    def test_the_smaller_of_promised_and_measured_counts(self) -> None:
        capacity = {"agent": 4, "memory": 32, "cpu": 8, "gpu": 1}
        used = [{"agent": 1, "memory": 8}, {"agent": 1, "memory": 8, "gpu": 1}]
        measured = {"memory": 10, "cpu": 20.0, "disk": 5}
        free = free_capacity(capacity, used, measured, {"memory": 4})
        self.assertEqual(free, {"agent": 2, "memory": 6, "cpu": 8, "gpu": 0})
        self.assertEqual(free, free_capacity(capacity, reversed(used), measured, {"memory": 4}))

    def test_free_is_never_negative(self) -> None:
        self.assertEqual(free_capacity({"cpu": 2}, [{"cpu": 4}], {"cpu": 0.0}, {"cpu": 1}), {"cpu": 0.0})

    def test_what_must_stay_free_counts_even_when_no_job_asks_for_it(self) -> None:
        self.assertTrue(is_below_reserve({"disk": 9}, {"disk": 10}))
        self.assertFalse(is_below_reserve({"disk": 10}, {"disk": 10, "license": 1}))

    def test_processor_use_is_measured_between_two_readings(self) -> None:
        system = self.root
        (system / "meminfo").write_text("MemTotal: 100 kB\nMemAvailable: 50 kB\n")
        (system / "stat").write_text("cpu 0 0 0 100 0 0 0 0 0 0\ncpu0 0\n")
        sensors = Sensors(self.root, system, cores=8)
        (system / "stat").write_text("cpu 30 0 0 110 0 0 0 0 0 0\ncpu0 0\n")
        measured = sensors.measure()
        self.assertEqual((measured["cpu"], measured["memory"]), (2.0, 50 * 1024))
        self.assertEqual(sensors.measure()["cpu"], 2.0)


class PretendStore:
    def __init__(self) -> None:
        self.stored: list[str] = []

    def put_evidence(self, sha256: str, path: Path) -> None:
        assert path.read_text() == f"content of {sha256}"
        self.stored.append(sha256)


class SpoolTest(FolderCase):
    def spool(self) -> Spool:
        return Spool(self.root / "spool", self.clock)

    def put(self, spool: Spool, name: str, *hashes: str, **extra: Any) -> None:
        files = {}
        for sha256 in hashes:
            files[sha256] = self.root / sha256
            files[sha256].write_text(f"content of {sha256}")
        evidence = [{"sha256": sha256} for sha256 in hashes]
        spool.put({"key": f"key-{name}", "token": f"../{name}", "evidence": evidence, **extra}, files)

    def keys(self, spool: Spool) -> list[str]:
        return [result["key"] for result in spool.ready()]

    def test_a_result_survives_a_restart_and_waits_for_its_evidence(self) -> None:
        self.put(self.spool(), "a", "hash-1")
        (self.root / "hash-1").unlink()
        spool, store = self.spool(), PretendStore()
        self.assertEqual((self.keys(spool), spool.missing_evidence()), ([], ("hash-1",)))
        spool.upload(store, "hash-1")  # type: ignore[arg-type]
        self.assertEqual(self.keys(spool), ["key-a"])
        self.assertEqual(self.keys(self.spool()), ["key-a"])

    def test_an_accepted_result_is_kept_for_a_coordinator_that_lost_it(self) -> None:
        spool = self.spool()
        spool.meet("boot-1")
        self.put(spool, "a")
        spool.accept(["key-a"])
        self.assertEqual((self.keys(spool), spool.unanswered()), ([], []))
        spool.meet("boot-1")
        self.assertEqual(self.keys(spool), [])
        spool.meet("boot-2")
        self.assertEqual(self.keys(spool), ["key-a"])

    def test_old_results_and_their_files_go(self) -> None:
        spool = self.spool()
        self.put(spool, "a", "shared", "only-a")
        self.put(spool, "b", "shared")
        spool.accept(["key-a"])
        self.now += KEPT_AFTER_ACCEPTED_S - 1
        spool.purge()
        self.assertTrue(spool.has("../a"))
        self.now += 1
        spool.purge()
        left = sorted(path.name for path in (self.root / "spool" / "evidence").iterdir())
        self.assertEqual((spool.has("../a"), spool.has("../b"), left), (False, True, ["shared"]))

    def test_a_refused_result_is_forgotten(self) -> None:
        spool = self.spool()
        self.put(spool, "a")
        spool.drop(["key-a"])
        self.assertEqual(spool.unanswered(), [])
        self.assertEqual(list((self.root / "spool" / "results").iterdir()), [])

    def test_a_group_fits_in_one_request(self) -> None:
        spool = self.spool()
        for name in "abc":
            self.put(spool, name, text="x" * (900 << 10))
        self.assertEqual(self.keys(spool), ["key-a", "key-b"])
        spool.accept(["key-a", "key-b"])
        self.assertEqual(self.keys(spool), ["key-c"])


class FactTest(FolderCase):
    def test_a_fact_is_sent_when_it_changes(self) -> None:
        board = FactBoard()
        fact = Fact("request/r-1/git.merged", False, basis="c1")
        board.post(fact, 1.0)
        board.post(fact, 5.0)
        self.assertEqual(board.waiting(), ((fact, 1.0),))
        board.sent([fact])
        board.post(fact, 6.0)
        self.assertEqual(board.waiting(), ())
        board.post(Fact("request/r-1/git.merged", True, basis="c1"), 7.0)
        self.assertEqual([item.value for item, _ in board.waiting()], [True])

    def test_a_change_during_the_request_is_not_lost(self) -> None:
        board = FactBoard()
        old, new = Fact("k", 1), Fact("k", 2)
        board.post(old, 1.0)
        board.post(new, 2.0)
        board.sent([old])
        self.assertEqual(board.waiting(), ((new, 2.0),))

    def test_a_fact_that_expires_is_sent_again(self) -> None:
        board = FactBoard()
        fact = Fact("request/r-1/agent.advice", "continue", expires=True)
        board.post(fact, 1.0)
        board.sent([fact])
        board.post(fact, 2.0)
        self.assertEqual(board.waiting(), ((fact, 2.0),))

    def test_commits_are_compared_again_only_when_the_base_moved(self) -> None:
        remote = PretendRepository()
        watch = RepositoryWatch(remote)  # type: ignore[arg-type]
        item = {"project": "p", "repository": "r", "base": "origin/main"}
        commits = [{"subject": "request/r-1", "commit": "c1"}, {"subject": "request/r-2", "commit": "c2"}]
        facts = watch.observe({**item, "commits": commits})
        self.assertEqual(
            [(fact.key, fact.value, fact.basis) for fact in facts],
            [
                ("project/p/base.commit", "base-1", ""),
                ("request/r-1/git.merged", True, "c1"),
                ("request/r-2/git.merged", False, "c2"),
            ],
        )
        watch.observe({**item, "commits": commits})
        self.assertEqual(remote.compared, ["c1", "c2"])
        remote.tip, remote.merged = "base-2", {"c1", "c2"}
        facts = watch.observe({**item, "commits": commits[1:]})
        self.assertEqual(remote.compared, ["c1", "c2", "c2"])
        self.assertTrue(facts[-1].value)


class PretendRepository:
    def __init__(self) -> None:
        self.tip, self.merged, self.compared = "base-1", {"c1"}, list[str]()

    def get(self, _url: str) -> "PretendRepository":
        return self

    def remote_tip(self, branch: str) -> str:
        assert branch == "main"
        return self.tip

    def require(self, _commits: list[str]) -> None:
        pass

    def is_ancestor(self, commit: str, _of: str) -> bool:
        self.compared.append(commit)
        return commit in self.merged


class MailboxTest(FolderCase):
    def read(self) -> list[str]:
        messenger = Messenger(MessageStore(self.root), load_settings(), self.clock)
        return [message.text for message in messenger.read(READER).messages]

    def test_a_repeated_message_is_read_once_and_then_reported(self) -> None:
        message = {"id": 7, "key": "k", "text": "Deliver what is ready", "priority": "urgent"}
        mailbox = Mailbox(self.clock)
        mailbox.deliver(message, self.root)
        mailbox.deliver(message, self.root)
        self.assertEqual(mailbox.receipts(), [])
        self.assertEqual(self.read(), ["Deliver what is ready"])
        self.assertEqual(mailbox.receipts(), [7])
        Mailbox(self.clock).deliver(message, self.root)
        self.assertEqual(self.read(), [])
        mailbox.reported([7])
        self.assertEqual(mailbox.receipts(), [])

    def test_a_long_message_is_left_in_a_file(self) -> None:
        Mailbox(self.clock).deliver({"id": 7, "text": "long " * 2000}, self.root)
        (text,) = self.read()
        self.assertEqual(Path(text.rsplit(" ", 1)[1]).read_text(), "long " * 2000)


class PauseTest(unittest.TestCase):
    def test_the_time_left_shrinks_until_the_coordinator_knows(self) -> None:
        pauses = Pauses()
        pauses.add("account-a", failed(Cause.QUOTA, "limit", not_before_s=60.0), now=100.0)
        pauses.add("account-b", failed(Cause.LOGIN, "login"), now=100.0)
        waiting = pauses.waiting()
        self.assertEqual([pause.to_dict(110.0)["paused_for_s"] for pause in waiting], [50.0, None])
        pauses.sent(waiting)
        self.assertEqual(pauses.waiting(), ())


class PretendProcess:
    def __init__(self, ticks: list[float]) -> None:
        self.ticks = ticks

    def wait(self, seconds: float, _wake: int) -> bool:
        self.ticks.append(seconds)
        return False


class PretendAdapter:
    """Reports the given sizes of output, one for each look, and ends only when it is stopped."""

    silence_s = None

    def __init__(self, sizes: Any, last: Observation) -> None:
        self.sizes, self.last, self.stopped = iter(sizes), last, False

    def start(self, assignment: Assignment, folder: Path) -> Handle:
        raise NotImplementedError

    def attach(self, folder: Path) -> Handle | None:
        raise NotImplementedError

    def observe(self, _handle: Handle) -> Observation:
        size = None if self.stopped else next(self.sizes, None)
        return self.last if size is None else Observation(True, size)

    def stop(self, _handle: Handle) -> None:
        self.stopped = True


class SuperviseTest(unittest.TestCase):
    """Every look takes ten seconds on the clock of the test."""

    def end(self, sizes: Any, last: Observation | None = None, **limits: Any) -> Observation:
        ticks: list[float] = []
        self.stop = getattr(self, "stop", StopSignal())
        adapter = PretendAdapter(sizes, last or Observation(False, 0, Cause.CRASH, None, was_killed=True))
        chosen = Limits(**{"deadline": 1000.0, "silence_s": None, "memory_is_limited": False, **limits})
        watch = Watch(chosen, self.stop, lambda: 10.0 * len(ticks))
        handle = Handle(PretendProcess(ticks), None)  # type: ignore[arg-type]
        self.looks = ticks
        return supervise(adapter, handle, watch)

    def test_silence_ends_the_work_and_output_resets_it(self) -> None:
        self.assertIs(self.end([0, 0, 1, 1, *[2] * 99], silence_s=30.0).cause, Cause.SILENCE)
        self.assertEqual(len(self.looks), 7)

    def test_work_that_never_wrote_ends_after_the_first_output_limit(self) -> None:
        seen = self.end(itertools.repeat(0), first_output_s=30.0, silence_s=500.0)
        self.assertEqual((seen.cause, len(self.looks)), (Cause.SILENCE, 3))
        self.assertIn("never wrote anything", seen.reason)

    def test_after_the_first_byte_only_silence_counts(self) -> None:
        seen = self.end([0, 1, *[1] * 99], first_output_s=20.0, silence_s=60.0)
        self.assertEqual((seen.cause, seen.reason, len(self.looks)), (Cause.SILENCE, "", 7))

    def test_the_deadline_ends_work_that_is_still_talking(self) -> None:
        self.assertIs(self.end(itertools.count(), deadline=50.0, silence_s=30.0).cause, Cause.TIMEOUT)

    def test_a_stop_is_never_reported_as_memory(self) -> None:
        self.stop = StopSignal()
        self.stop.request("cancelled")
        self.assertIs(self.end(itertools.count(), memory_is_limited=True).cause, Cause.STOPPED)

    def test_a_kill_nobody_asked_for_is_memory_only_when_the_machine_limits_it(self) -> None:
        self.assertIs(self.end([], memory_is_limited=True).cause, Cause.MEMORY)
        self.assertIs(self.end([]).cause, Cause.CRASH)

    def test_a_closing_worker_leaves_the_work_alone(self) -> None:
        self.stop = StopSignal()
        self.stop.abandon()
        with self.assertRaises(AbandonedError):
            self.end(itertools.count())


class NameTest(unittest.TestCase):
    def test_only_plain_branch_names_pass(self) -> None:
        for name in ("main", "astronous/r-1/0123abcd", "v1.2_x"):
            self.assertTrue(is_branch_name(name), name)
        for name in (
            "",
            "-x",
            "a..b",
            "a/../b",
            "/a",
            "a/",
            "a//b",
            "a b",
            "a:b",
            ".a",
            "a/.b",
            "a.lock",
            "a\n",
        ):
            self.assertFalse(is_branch_name(name), name)

    def test_the_address_of_the_coordinator(self) -> None:
        self.assertEqual(Address.parse("http://127.0.0.1:7410/"), Address("http", "127.0.0.1", 7410, ""))
        with self.assertRaisesRegex(Exception, "must be like"):
            Address.parse("127.0.0.1:7410")

    def test_a_result_has_every_field_of_the_contract(self) -> None:
        result = Outcome(Cause.CRASH).to_result({"key": "k", "token": "t"}, 1.0)
        self.assertEqual(
            set(result),
            {"key", "token", "status", "cause", "exit_code", "commit", "output", "session", "usage"}
            | {"evidence", "duration_s", "not_before_s"},
        )


class OrderTest(unittest.TestCase):
    def test_the_order_of_jobs_never_changes_what_is_free(self) -> None:
        used = [{"cpu": number, "agent": 1} for number in range(8)]
        expected = free_capacity({"cpu": 64, "agent": 9}, used, {}, {})
        for seed in range(50):
            random.Random(seed).shuffle(used)
            self.assertEqual(free_capacity({"cpu": 64, "agent": 9}, used, {}, {}), expected)


if __name__ == "__main__":
    unittest.main()

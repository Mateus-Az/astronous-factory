"""Who may take a job, who may end it, and what a restart or a power cut leaves."""

import shutil
import threading
import unittest
from collections import Counter
from collections.abc import Callable
from unittest import mock

from astronous.common.errors import StateError
from astronous.coordinator.api import Role
from astronous.coordinator.database import Database, checkpoint
from astronous.coordinator.ledger import Cycle
from astronous.coordinator.store import Change
from astronous.engine.actions import Action, ActionKind
from tests.unit.test_coordinator_flow import WholePathTest, observe_base, only_job
from tests.unit.test_coordinator_world import GRACE, LEASE, Worker, World, WorldTest, commit, make_result

INSERT = (
    "INSERT INTO jobs (key, subject, kind, slot, entry, basis, number, project, machine, status, rank, spec, "
    "uses, created_at) VALUES (?, 'request/none', 'run', 'run:gate', 1, '-', 1, 'web-shop', ?, 'queued', ?, ?, ?, 0)"
)
SPEC = '{"kind": "command", "job": "gate", "uses": {"cpu": 1}, "workspace": {"start_commit": ""}}'


class ClaimTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()

    def queue(self, count: int, machine: str = "machine-a") -> None:
        rows = [
            (f"{machine}/job-{number}", machine, number, SPEC, f'{{"machine:{machine}/cpu": 1}}')
            for number in range(count)
        ]
        self.world.runtime.store.change(lambda change: change.connection.executemany(INSERT, rows))

    def test_two_claims_never_share_a_job(self) -> None:
        self.queue(120)
        self.queue(80, "machine-b")
        workers = [self.world.join(machine) for machine in ("machine-a", "machine-b")]
        found: list[tuple[str, str]] = []

        def take(worker: Worker) -> None:
            while jobs := worker.claim():
                found.extend((worker.machine, job["key"]) for job in jobs)

        threads = [threading.Thread(target=take, args=(workers[number % 2],)) for number in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(found), 200)
        self.assertEqual(max(Counter(key for _, key in found).values()), 1)
        self.assertTrue(all(key.startswith(machine) for machine, key in found))

    def test_a_claim_takes_only_what_fits_and_at_most_eight(self) -> None:
        self.queue(20)
        worker = self.world.join()
        self.assertEqual([job["key"] for job in worker.claim(cpu=2)], ["machine-a/job-0", "machine-a/job-1"])
        self.assertEqual(len(worker.claim()), 8)

    def test_heartbeat_is_one_write(self) -> None:
        self.queue(100)
        worker = self.world.join()
        while worker.claim():
            pass
        self.assertEqual(len(worker.held), 100)
        writer = self.world.runtime.store.database.writer
        before = writer.total_changes
        self.assertEqual(worker.sync(measured={"cpu": 3})["stop"], [])
        self.assertEqual(writer.total_changes - before, 1)

    def test_repeated_sync_has_one_effect(self) -> None:
        self.queue(1)
        worker = self.world.join()
        job = worker.claim()[0]
        self.world.runtime.memory.pools.take(job["key"], {"machine:machine-a/cpu": 1})
        released: list[str] = []
        self.world.runtime.store.listen(lambda change: released.extend(change.released))
        answers = [worker.sync(results=[make_result(job)])["accepted"] for _ in range(3)]
        self.assertEqual(answers, [[job["key"]]] * 3)
        self.assertEqual(released, [job["key"]])
        self.assertEqual(len(self.world.rows("SELECT 1 FROM facts WHERE key LIKE '%gate.result'")), 1)

    def test_a_result_needs_the_token_of_its_job(self) -> None:
        self.queue(1)
        worker = self.world.join()
        job = worker.claim()[0]
        refused = worker.sync(results=[{**make_result(job), "token": "guess"}])["refused"]
        self.assertEqual(refused, [{"key": job["key"], "reason": "unknown token"}])
        stranger = self.world.join("machine-b")
        self.assertEqual(stranger.sync(results=[make_result(job)])["accepted"], [])

    def test_unreadable_result_does_not_hold_the_others_back(self) -> None:
        self.queue(2)
        worker = self.world.join()
        first, second = worker.claim()
        broken = make_result(
            first, evidence=[{"name": "a.png", "variant": "wide", "sha256": "0" * 64, "size": 1}]
        )
        reply = worker.sync(results=[broken, make_result(second)])
        self.assertEqual(reply["accepted"], [second["key"]])
        self.assertIn("evidence not stored", reply["refused"][0]["reason"])
        self.assertEqual(
            self.world.rows("SELECT status FROM jobs WHERE key = ?", first["key"])[0]["status"], "leased"
        )

    def test_grant_whose_reply_was_lost_is_given_up_after_three_heartbeats(self) -> None:
        self.queue(1)
        worker = self.world.join()
        worker.claim()
        worker.held.clear()
        self.world.now += 29
        worker.sync()
        self.assertEqual(self.world.rows("SELECT status FROM jobs")[0]["status"], "leased")
        self.world.now += 2
        worker.sync()
        self.assertEqual(self.world.rows("SELECT status FROM jobs")[0]["status"], "lost")

    def test_worker_may_not_report_an_approval(self) -> None:
        worker = self.world.join()
        for key in (
            "batch/b-1/approval.answer",
            "request/r-1/gate.result",
            "project/base.commit",
            "git.merged",
        ):
            reply = worker.send(facts=[{"key": key, "value": "approve"}])
            self.assertEqual((reply.status, reply.body["error"]["code"]), (403, "not_observable"), key)
        self.assertEqual(self.world.rows("SELECT key FROM facts"), [{"key": "project/web-shop/base.commit"}])


class SessionTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()

    def refusal(self, worker: Worker) -> str:
        reply = worker.send()
        self.assertEqual(reply.status, 409)
        return str(reply.body["error"]["code"])

    def test_the_newer_worker_of_a_machine_wins(self) -> None:
        old, new = self.world.join(), self.world.join()
        self.assertEqual(self.refusal(old), "session_replaced")
        self.assertEqual(new.send().status, 200)

    def test_restart_makes_workers_join_and_keeps_their_agents(self) -> None:
        worker = self.world.join()
        self.world.request("cart")
        job = only_job(self, self.world, worker)
        self.world.stop()
        self.world.now += 60
        self.world.start()
        self.assertEqual(self.refusal(worker), "join_again")
        again = self.world.join(holding=[{"key": job["key"], "token": job["token"]}])
        self.assertEqual((again.joined["keep"], again.joined["stop"]), ([job["key"]], []))
        again.held = worker.held
        self.assertEqual(
            again.finish(job, commit=commit(1), output={"status": "delivered"})["accepted"], [job["key"]]
        )

    def test_restart_gives_every_live_lease_a_full_turn(self) -> None:
        self.world.join()
        self.world.now += LEASE - 1
        self.world.stop()
        self.world.start()
        self.assertEqual(
            self.world.rows("SELECT lease_until FROM machines")[0]["lease_until"], self.world.now + LEASE
        )

    def test_joining_without_a_job_gives_it_up(self) -> None:
        worker = self.world.join()
        self.world.request("cart")
        job = only_job(self, self.world, worker)
        self.world.join()
        self.assertEqual(
            self.world.rows("SELECT status FROM jobs WHERE key = ?", job["key"])[0]["status"], "lost"
        )

    def test_work_queued_for_another_machine_is_not_adopted(self) -> None:
        self.world.join()
        self.world.request("cart")
        self.world.run()
        key = self.world.rows("SELECT key FROM jobs WHERE status = 'queued'")[0]["key"]
        other = self.world.join("machine-b", holding=[{"key": key, "token": "old"}])
        self.assertEqual((other.joined["keep"], other.joined["stop"]), ([], [key]))
        self.assertEqual(self.world.rows("SELECT status FROM jobs WHERE key = ?", key)[0]["status"], "queued")

    def test_finished_work_is_not_taken_up_again(self) -> None:
        worker = self.world.join()
        self.world.request("cart")
        job = only_job(self, self.world, worker)
        worker.finish(job, commit=commit(1), output={"status": "delivered"})
        again = self.world.join(holding=[{"key": job["key"], "token": job["token"]}])
        self.assertEqual((again.joined["keep"], again.joined["stop"]), ([], [job["key"]]))
        status = self.world.rows("SELECT status FROM jobs WHERE key = ?", job["key"])[0]["status"]
        self.assertEqual(status, "finished")

    def test_unknown_machine_is_told_so(self) -> None:
        reply = self.world.call(Role.WORKER, "POST", "machines/machine-z/join", {"boot_id": "boot"})
        self.assertEqual((reply.status, reply.body["error"]["code"]), (404, "unknown_machine"))


class PowerCutTest(WorldTest):
    def test_unclean_start_adopts_and_never_duplicates(self) -> None:
        world = self.make_world()
        worker, other = world.join(), world.join("machine-b")
        observe_base(worker)
        world.request("cart")
        world.run()
        database = world.runtime.store.database
        saved = self.folder / "saved.db"
        database.writer.execute("VACUUM INTO ?", (str(saved),))
        job = worker.claim()[0]
        world.stop()
        for name in ("state.db-wal", "state.db-shm"):
            (self.folder / "home" / name).unlink(missing_ok=True)
        shutil.copy(saved, database.path)
        world.start()
        world.request("checkout")
        self.assertFalse(world.runtime.is_granting())
        elsewhere = world.join("machine-b")
        self.assertEqual(elsewhere.claim(), [])
        self.assertFalse(world.runtime.is_granting())
        again = world.join(
            holding=[{"key": job["key"], "token": job["token"]}, {"key": "x/y", "token": "gone"}]
        )
        self.assertEqual((again.joined["keep"], again.joined["stop"]), ([job["key"]], ["x/y"]))
        self.assertTrue(world.runtime.is_granting())
        world.run()
        claimed = [item["key"] for item in (*again.claim(), *elsewhere.claim())]
        self.assertNotIn(job["key"], claimed)
        self.assertEqual(len(claimed), 1)
        del other

    def test_machine_that_never_returns_does_not_hold_the_factory(self) -> None:
        world = self.make_world()
        world.join()
        database = world.runtime.store.database
        saved = self.folder / "saved.db"
        database.writer.execute("VACUUM INTO ?", (str(saved),))
        world.stop()
        shutil.copy(saved, database.path)
        world.start()
        self.assertFalse(world.runtime.is_granting())
        world.now += LEASE
        self.assertTrue(world.runtime.is_granting())

    def test_damaged_database_is_not_replaced(self) -> None:
        path = self.folder / "state.db"
        Database(path, "one").close()
        content = path.read_bytes()
        path.write_bytes(b"not a database at all" + content[21:])
        damaged = path.read_bytes()
        with self.assertRaisesRegex(StateError, "damaged"):
            Database(path, "two")
        self.assertEqual(path.read_bytes(), damaged)
        path.write_bytes(content)
        database = Database(path, "three")
        rows = [(f"key-{number}", "x" * 500) for number in range(500)]
        database.writer.executemany("INSERT INTO meta VALUES (?, ?)", rows)
        checkpoint(database.writer)
        database.writer.close()
        with path.open("r+b") as stream:
            stream.seek(path.stat().st_size - 3 * 4096)
            stream.write(b"\xff" * 4096)
        with self.assertRaisesRegex(StateError, "damaged"):
            Database(path, "four")
        path.write_bytes(b"")
        with self.assertRaisesRegex(StateError, "empty"):
            Database(path, "five")


class LateDecisionTest(WorldTest):
    """The world may change between the moment a cycle reads it and the moment it writes."""

    def commit(self, world: World, action: Action) -> str:
        cycle = Cycle(world.now, "{}", [action], {action.subject: "web-shop"})
        ledger = world.runtime.active.ledger
        return world.runtime.store.change(lambda change: ledger.commit(change, cycle))[action.key]

    def test_work_whose_machine_renewed_meanwhile_is_not_given_up(self) -> None:
        world = self.make_world()
        worker = world.join()
        world.request("cart")
        job = only_job(self, world, worker)
        key = "request/cart/close_work:start_agent:builder/e2/-/a1"
        action = Action(key, ActionKind.CLOSE_WORK, "request/cart", "lease", arguments={"work": job["key"]})
        world.now += LEASE + GRACE - 1
        self.assertEqual(self.commit(world, action), "stale")
        world.now += 1
        self.assertEqual(self.commit(world, action), "done")
        self.assertEqual(world.rows("SELECT status FROM jobs WHERE key = ?", job["key"])[0]["status"], "lost")

    def test_decision_about_an_older_version_does_nothing(self) -> None:
        world = self.make_world()
        world.request("cart")
        key = "request/cart/move:escalated/e1/-/a1"
        action = Action(key, ActionKind.MOVE, "request/cart", "R4", 1, version=7, to="escalated", reason="no")
        self.assertEqual(self.commit(world, action), "stale")
        self.assertEqual(world.stage("request/cart"), "queue")

    def test_failed_check_never_passes_as_proof(self) -> None:
        world = self.make_world()
        worker = world.join()
        world.request("cart")
        build = only_job(self, world, worker)
        worker.finish(build, commit=commit(1), output={"status": "delivered"})
        world.run()
        row = world.rows("SELECT entry, version FROM subjects WHERE id = 'request/cart'")[0]
        for value, expected in (("failed", "gate"), ("passed", "batch")):
            facts = {"gate.result": {"value": value, "evidence": "", "reason": ""}}
            action = Action(
                f"request/cart/move:batch/e{row['entry']}/-/a{len(value)}{value == 'passed':d}",
                ActionKind.MOVE,
                "request/cart",
                "R14",
                row["entry"],
                row["version"],
                "batch",
                {"facts": facts},
            )
            self.commit(world, action)
            self.assertEqual(world.stage("request/cart"), expected)


class BarrierTest(WorldTest):
    def test_merge_is_not_claimable_before_its_decision_is_on_the_disk(self) -> None:
        journey = WholePathTest()
        journey.setUp()
        self.addCleanup(journey.doCleanups)
        journey.reach_approval()
        store = journey.world.runtime.store
        held: list[Callable[[Change], None]] = []
        with mock.patch.object(store, "when_durable", held.append):
            journey.answer("approve")
            journey.world.run()
            self.assertEqual(len(journey.world.rows("SELECT 1 FROM jobs WHERE kind = 'merge'")), 1)
            row = ("other", "machine-a", 0, SPEC, "{}")
            store.change(lambda change: change.connection.execute(INSERT, row))
            self.assertEqual([job["key"] for job in journey.worker.claim()], ["other"])
        store.change(held[0])
        self.assertEqual([job["spec"]["kind"] for job in journey.worker.claim()], ["merge"])

    def test_durable_change_returns_after_a_full_checkpoint(self) -> None:
        world = self.make_world()
        with world.runtime.store.database.read() as connection:
            connection.execute("SELECT * FROM subjects").fetchall()
            done = threading.Event()
            world.runtime.store.change(
                lambda change: change.connection.execute("INSERT INTO meta VALUES ('a', '1')")
            )
            world.runtime.store.when_durable(lambda change: done.set())
            # An open reader keeps the log from being copied whole, so nothing may be reported as durable.
            self.assertFalse(done.wait(0.05))
        self.assertTrue(done.wait(5))


if __name__ == "__main__":
    unittest.main()

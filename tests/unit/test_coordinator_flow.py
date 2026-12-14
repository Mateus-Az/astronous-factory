"""Requests that travel the whole default flow through the real tables, with a scripted worker at the other end."""

import hashlib
import io
import json
import unittest
import zlib
from dataclasses import replace
from typing import Any

from astronous.coordinator.announcer import read_matters
from astronous.coordinator.api import Role
from astronous.coordinator.ledger import read_record
from astronous.coordinator.self_approval import CHECKS, failed_checks
from astronous.engine.facts import Fact, FactStatus
from tests.unit.test_coordinator_world import (
    BASE,
    GRACE,
    LEASE,
    Worker,
    World,
    WorldTest,
    commit,
    make_configuration,
)

APPROVED = {"verdict": "approve", "findings": []}
REJECTED = {"verdict": "changes", "findings": [{"claim": "the total is wrong", "file": "cart.py"}]}


def observe_base(worker: Worker, value: str = BASE) -> None:
    worker.sync(facts=[{"key": "project/web-shop/base.commit", "value": value}])


def observe_merged(worker: Worker, subject: str, head: str) -> None:
    worker.sync(facts=[{"key": f"{subject}/git.merged", "value": True, "basis": head}])


def only_job(test: unittest.TestCase, world: World, worker: Worker) -> dict[str, Any]:
    world.run()
    jobs = worker.claim()
    test.assertEqual(len(jobs), 1, [job["key"] for job in jobs])
    return jobs[0]


def deliver(test: unittest.TestCase, world: World, worker: Worker, head: str) -> None:
    """Take a request through build, gate and review."""
    worker.finish(
        only_job(test, world, worker), commit=head, output={"status": "delivered"}, session="talk-1"
    )
    worker.finish(only_job(test, world, worker))
    worker.finish(only_job(test, world, worker), output=APPROVED)
    world.run()


def store_shots(world: World) -> list[dict[str, Any]]:
    """Upload one picture per variant, as a worker does before its result."""
    found = []
    for variant in ("wide", "narrow"):
        content = variant.encode()
        sha256 = hashlib.sha256(content).hexdigest()
        world.runtime.blobs.save(sha256, io.BytesIO(content), len(content))
        found.append({"name": f"{variant}.png", "variant": variant, "sha256": sha256, "size": len(content)})
    return found


class WholePathTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def reach_approval(self) -> str:
        """Take one request to the question a person answers; return the batch."""
        self.request = self.world.request("cart")
        deliver(self, self.world, self.worker, commit(1))
        assemble = only_job(self, self.world, self.worker)
        self.assertEqual(assemble["spec"]["kind"], "assemble")
        self.assertEqual(assemble["spec"]["members"][0]["commit"], commit(1))
        self.worker.finish(assemble, commit=commit(9))
        self.worker.finish(only_job(self, self.world, self.worker))
        shots = only_job(self, self.world, self.worker)
        self.worker.finish(shots, evidence=store_shots(self.world))
        self.world.run()
        return str(assemble["spec"]["subject"])

    def answer(self, value: str, question: Any = None, **changes: Any) -> Any:
        question = question or self.world.ask("GET", "questions")["items"][0]
        path = f"questions/{question['id'].replace('/', '%2F')}/answer"
        body = {"answer": value, "by": "owner", "basis": question["basis"], **changes}
        return self.world.call(Role.OPERATOR, "POST", path, body)

    def test_a_request_reaches_main_only_by_proof_from_git(self) -> None:
        batch = self.reach_approval()
        self.assertEqual(self.world.stage(self.request), "approval")
        self.assertEqual(len(self.world.ask("GET", "questions")["items"][0]["evidence"]), 2)
        self.assertEqual(self.answer("approve").status, 200)
        self.world.run()
        self.world.reach_disk()
        merge = only_job(self, self.world, self.worker)
        place = merge["spec"]["workspace"]
        self.assertEqual(
            (place["branch"], place["start_commit"], place["expected_base"]), ("main", commit(9), BASE)
        )
        self.worker.finish(merge)
        self.world.run()
        self.assertEqual(self.world.stage(batch), "merge")
        observe_merged(self.worker, batch, commit(9))
        observe_merged(self.worker, self.request, commit(1))
        self.world.run()
        self.assertEqual((self.world.stage(batch), self.world.stage(self.request)), ("main", "main"))

    def test_every_decision_can_be_explained_and_repeated(self) -> None:
        self.reach_approval()
        rules = [item["rule"] for item in self.world.ask("GET", "requests/cart/explain")["items"]]
        for rule in ("R6", "R7", "R16", "R15", "R17", "R20"):
            self.assertIn(rule, rules)
        replayed = self.world.ask("GET", "requests/cart/replay")["items"]
        self.assertEqual(len(replayed), len({(item["id"], item["subject"]) for item in replayed}))
        self.assertGreater(len(replayed), 10)
        self.assertTrue(all(item["same"] for item in replayed), replayed)

    def test_replay_tells_a_decision_that_its_facts_do_not_give(self) -> None:
        self.reach_approval()
        (row,) = self.world.rows("SELECT min(journal_id) AS id FROM decisions WHERE subject = 'request/cart'")
        with self.world.runtime.store.database.read() as connection:
            record = read_record(connection, row["id"])
        (decision,) = (item for item in record["decisions"] if item["subject"]["id"] == "cart")
        decision["actions"][0]["reason"] = "invented"
        blob = zlib.compress(json.dumps(record).encode())
        self.world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE journal SET record = ? WHERE id = ?", (blob, row["id"])
            )
        )
        replayed = self.world.ask("GET", "requests/cart/replay")["items"]
        self.assertEqual([item["id"] for item in replayed if not item["same"]], [row["id"]])

    def test_answer_is_bound_to_the_commit_shown(self) -> None:
        batch = self.reach_approval()
        self.world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE subjects SET commit_id = ? WHERE id = ?", (commit(10), batch)
            )
        )
        reply = self.answer("approve")
        self.assertEqual((reply.status, reply.body["error"]["code"]), (409, "stale_question"))
        self.assertEqual(self.world.rows("SELECT 1 FROM jobs WHERE kind = 'merge'"), [])

    def test_the_machine_that_merged_proves_it_though_another_one_watches(self) -> None:
        self.world.ask("POST", "machines/machine-a/drain", {"by": "owner"})
        self.worker = self.world.join("machine-b")
        self.reach_approval()
        self.answer("approve")
        self.world.run()
        self.world.reach_disk()
        self.assertEqual(self.worker.sync()["watch"], [])
        merged = self.worker.finish(only_job(self, self.world, self.worker))
        self.assertEqual([item["project"] for item in merged["watch"]], ["web-shop"])
        for item in merged["watch"][0]["commits"]:
            fact = {"key": f"{item['subject']}/git.merged", "value": True, "basis": item["commit"]}
            self.worker.sync(facts=[fact])
        self.world.run()
        self.assertEqual(self.world.stage(self.request), "main")
        self.assertEqual(self.worker.sync()["watch"], [])

    def test_only_the_named_people_approve(self) -> None:
        self.reach_approval()
        self.assertEqual(self.answer("approve", by="somebody").status, 403)
        self.assertEqual(self.answer("perhaps").status, 400)

    def test_rejected_batch_sends_its_requests_back_with_the_reason(self) -> None:
        batch = self.reach_approval()
        self.assertEqual(self.answer("reject", note="the button is hidden").status, 200)
        build = only_job(self, self.world, self.worker)
        self.assertEqual(self.world.stage(batch), "closed")
        self.assertEqual(build["spec"]["role"], "builder")
        self.assertIn("the button is hidden", str(build["spec"]["input"]["findings"]))
        # The batch decided it, not the request, and whoever asks why must find it all the same.
        told = self.world.ask("GET", "requests/cart/explain")
        self.assertNotIn("the button is hidden", str(told["items"]))
        self.assertIn("approval.answer is reject (the button is hidden)", str(told["batches"]))

    def test_a_question_waits_for_who_may_answer_until_it_is_answered(self) -> None:
        self.reach_approval()
        people = {"approve_batch": ("ana",), "answer_request": ("bo",)}
        with self.world.runtime.store.database.read() as connection:
            (matter,) = read_matters(connection, people, self.world.now)
        self.assertEqual((matter.person, matter.project), ("ana", "web-shop"))
        self.assertEqual(self.answer("approve").status, 200)
        with self.world.runtime.store.database.read() as connection:
            self.assertEqual(read_matters(connection, people, self.world.now), [])

    def test_moved_base_voids_the_approval(self) -> None:
        batch = self.reach_approval()
        question = self.world.ask("GET", "questions")["items"][0]
        observe_base(self.worker, "c" * 40)
        self.world.run()
        self.assertEqual((self.world.stage(batch), self.world.stage(self.request)), ("batch", "batch"))
        self.assertEqual(self.answer("approve", question).status, 409)
        # Nobody can answer it any more, so nobody is asked.
        self.assertEqual(self.world.ask("GET", "questions")["items"], [])
        self.assertEqual(self.world.ask("GET", "status")["questions"], 0)

    def test_missing_variant_is_a_failed_try_and_not_a_pass(self) -> None:
        self.world.request("cart")
        deliver(self, self.world, self.worker, commit(1))
        self.worker.finish(only_job(self, self.world, self.worker), commit=commit(9))
        self.worker.finish(only_job(self, self.world, self.worker))
        shots = only_job(self, self.world, self.worker)
        self.worker.finish(shots, evidence=store_shots(self.world)[:1])
        self.world.run()
        job = self.world.rows("SELECT status, cause, reason FROM jobs WHERE key = ?", shots["key"])[0]
        self.assertEqual((job["status"], job["cause"]), ("failed", "invalid_output"))
        self.assertIn("narrow", job["reason"])
        self.assertEqual(self.world.ask("GET", "questions")["items"], [])


class ReturnedWorkTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def test_findings_reach_the_next_builder_in_the_same_conversation(self) -> None:
        self.world.request("cart")
        build = only_job(self, self.world, self.worker)
        self.worker.finish(build, commit=commit(1), output={"status": "delivered"}, session="talk-1")
        self.worker.finish(only_job(self, self.world, self.worker))
        self.worker.finish(only_job(self, self.world, self.worker), output=REJECTED)
        job = only_job(self, self.world, self.worker)
        again = job["spec"]
        self.assertEqual((again["session"], again["input"]["round"]), ("talk-1", 2))
        self.assertEqual(again["workspace"]["start_commit"], commit(1))
        self.assertIn("the total is wrong", str(again["input"]["findings"]))
        self.worker.finish(job, commit=commit(2), output={"status": "delivered"})
        self.worker.finish(only_job(self, self.world, self.worker))
        # The verdict on the first commit says nothing about the second one.
        self.assertEqual(only_job(self, self.world, self.worker)["spec"]["role"], "code")

    def test_failed_check_returns_the_work_and_a_crash_does_not(self) -> None:
        subject = self.world.request("cart")
        build = only_job(self, self.world, self.worker)
        self.worker.finish(build, commit=commit(1), output={"status": "delivered"})
        self.worker.finish(only_job(self, self.world, self.worker), "crash")
        self.world.run()
        self.assertEqual(self.world.stage(subject), "gate")
        self.world.now += 61
        self.worker.sync()
        check = only_job(self, self.world, self.worker)
        self.worker.finish(check, "exit", output={"reason": "two tests fail"})
        again = only_job(self, self.world, self.worker)["spec"]
        self.assertEqual(again["role"], "builder")
        self.assertIn("two tests fail", str(again["input"]["findings"]))

    def test_gate_whose_machines_fail_asks_a_person_and_never_the_builder(self) -> None:
        subject = self.world.request("cart")
        build = only_job(self, self.world, self.worker)
        self.worker.finish(build, commit=commit(1), output={"status": "delivered"})
        workers, machines = {"machine-a": self.worker, "machine-b": self.world.join("machine-b")}, []
        for _ in range(3):
            self.world.run()
            worker, job = next((worker, job) for worker in workers.values() for job in worker.claim())
            machines.append(worker.machine)
            self.assertEqual(job["spec"]["job"], "gate")
            worker.finish(job, "launch", output={"reason": "launch: check\nbuild-host does not answer"})
            self.world.now += 200
            for one in workers.values():
                one.sync()
        self.world.run()
        self.assertEqual(set(machines), {"machine-a", "machine-b"})
        self.assertEqual(self.world.stage(subject), "escalated")
        question = self.world.ask("GET", "questions")["items"][0]
        self.assertIn("build-host does not answer", question["text"])
        self.assertEqual(question["options"], ["retry", "cancel"])
        path = f"questions/{question['id'].replace('/', '%2F')}/answer"
        body = {"answer": "retry", "by": "maintainer", "basis": question["basis"]}
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", path, body).status, 200)
        self.world.run()
        self.assertEqual(self.world.stage(subject), "gate")

    def test_blocked_builder_asks_a_person_and_goes_on_with_the_answer(self) -> None:
        subject = self.world.request("cart")
        build = only_job(self, self.world, self.worker)
        self.worker.finish(build, output={"status": "blocked", "question": "which currency?"})
        self.world.run()
        self.assertEqual(self.world.stage(subject), "escalated")
        question = self.world.ask("GET", "questions")["items"][0]
        self.assertIn("which currency?", question["text"])
        path = f"questions/{question['id'].replace('/', '%2F')}/answer"
        body = {"answer": "retry", "by": "maintainer", "basis": question["basis"], "note": "euro"}
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", path, body).status, 200)
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", path, body).status, 200)
        self.assertIn("euro", str(only_job(self, self.world, self.worker)["spec"]["input"]["findings"]))

    def test_cancelled_request_stops_its_agent_first(self) -> None:
        subject = self.world.request("cart")
        job = only_job(self, self.world, self.worker)
        version = self.world.ask("GET", "requests/cart")["version"]
        self.world.ask("POST", "requests/cart/cancel", {"version": version, "reason": "not needed"})
        self.world.run()
        self.assertEqual(self.world.stage(subject), "build")
        stop = self.worker.sync()["stop"]
        self.assertEqual([item["token"] for item in stop], [job["token"]])
        self.worker.finish(job, "stopped")
        self.world.run()
        self.assertEqual(self.world.stage(subject), "cancelled")
        self.assertEqual(self.world.runtime.memory.pools.used(), {})

    def test_dependent_request_waits_for_main(self) -> None:
        first = self.world.request("cart")
        second = self.world.request("checkout", depends_on=["cart"])
        self.world.run()
        self.assertEqual(self.world.stage(second), "queue")
        self.worker.claim()
        self.world.runtime.store.change(
            lambda change: (
                change.connection.execute(
                    "UPDATE subjects SET stage = 'main', ended = 1 WHERE id = ?", (first,)
                ),
                change.facts.update({f"{first}/ended"}),
            )
        )
        self.world.run()
        self.assertEqual(self.world.stage(second), "build")


class PreviewTest(WorldTest):
    """A project that names a gate for `preview` takes pictures of each request before its review."""

    def setUp(self) -> None:
        super().setUp()
        project = make_configuration(self.folder).projects["web-shop"]
        gates = {**project.gates, "preview": "shots"}
        self.world = self.make_world(projects={"web-shop": replace(project, gates=gates)})
        self.worker = self.world.join()
        observe_base(self.worker)
        self.subject = self.world.request("cart")
        build = only_job(self, self.world, self.worker)
        self.worker.finish(build, commit=commit(1), output={"status": "delivered"})
        self.worker.finish(only_job(self, self.world, self.worker))
        self.preview = only_job(self, self.world, self.worker)

    def test_reviewer_receives_the_pictures_of_the_request(self) -> None:
        self.assertEqual(self.preview["spec"]["job"], "preview")
        self.assertEqual(self.preview["spec"]["workspace"]["start_commit"], commit(1))
        shots = store_shots(self.world)
        self.worker.finish(self.preview, evidence=shots)
        review = only_job(self, self.world, self.worker)["spec"]
        self.assertEqual(review["role"], "code")
        given = sorted(item["sha256"] for item in review["input"]["evidence"])
        self.assertEqual(given, sorted(item["sha256"] for item in shots))

    def test_failed_preview_returns_the_request_to_its_builder(self) -> None:
        self.worker.finish(self.preview, "exit", output={"reason": "the button is cut off"})
        again = only_job(self, self.world, self.worker)["spec"]
        self.assertEqual((again["role"], again["input"]["round"]), ("builder", 2))
        self.assertIn("the button is cut off", str(again["input"]["findings"]))
        self.assertEqual(self.world.stage(self.subject), "build")
        self.assertEqual(self.world.rows("SELECT id FROM subjects WHERE kind = 'batch'"), [])


class UnknownBaseTest(WorldTest):
    def test_nothing_starts_before_the_base_commit_is_known(self) -> None:
        world = World(self.folder, make_configuration(self.folder), knows_base=False)
        self.addCleanup(lambda: world.stop())
        worker = world.join()
        world.request("cart")
        world.run()
        self.assertEqual(worker.claim(), [])
        self.assertIn("base commit", world.ask("GET", "requests/cart/explain")["items"][-1]["reason"])
        observe_base(worker)
        self.assertEqual(only_job(self, world, worker)["spec"]["workspace"]["start_commit"], BASE)


class LostMachineTest(WorldTest):
    def test_expired_lease_returns_work_to_queue(self) -> None:
        world = self.make_world()
        worker = world.join()
        world.request("cart")
        job = only_job(self, world, worker)
        world.now += LEASE + GRACE - 1
        world.run()
        self.assertEqual(
            world.rows("SELECT status FROM jobs WHERE key = ?", job["key"])[0]["status"], "leased"
        )
        other = world.join("machine-b")
        world.now += 1
        world.run()
        before = world.rows("SELECT * FROM jobs WHERE key = ?", job["key"])
        self.assertEqual(before[0]["status"], "lost")
        late = worker.finish(job, commit=commit(1), output={"status": "delivered"})
        self.assertEqual([item["key"] for item in late["refused"]], [job["key"]])
        self.assertEqual(world.rows("SELECT * FROM jobs WHERE key = ?", job["key"]), before)
        world.now += 61
        other.sync()
        self.assertEqual(only_job(self, world, other)["spec"]["role"], "builder")


class SelfApprovalTest(WorldTest):
    """The factory answers its own approval only where the owner allows it and every check passed."""

    def start(self, approves_itself: bool) -> None:
        shop = make_configuration(self.folder).projects["web-shop"]
        projects = {"web-shop": replace(shop, approves_itself=approves_itself)}
        self.world = self.make_world(projects=projects)
        self.worker = self.world.join()
        observe_base(self.worker)
        self.world.request("cart")
        deliver(self, self.world, self.worker, commit(1))
        assemble = only_job(self, self.world, self.worker)
        self.worker.finish(assemble, commit=commit(9))
        self.batch = str(assemble["spec"]["subject"])
        self.worker.finish(only_job(self, self.world, self.worker))
        self.shots = only_job(self, self.world, self.worker)

    def reach_approval(self) -> None:
        self.worker.finish(self.shots, evidence=store_shots(self.world))
        self.world.run()

    def merges(self) -> list[dict[str, Any]]:
        return self.world.rows("SELECT key FROM jobs WHERE kind = 'merge' AND subject = ?", self.batch)

    def test_allowed_factory_approves_a_proven_batch_and_says_why(self) -> None:
        self.start(approves_itself=True)
        self.reach_approval()
        self.assertEqual(self.world.ask("GET", "questions")["items"], [])
        (asked,) = self.world.rows("SELECT answer, answered_by FROM questions WHERE subject = ?", self.batch)
        self.assertEqual((asked["answer"], asked["answered_by"]), ("approve", "factory"))
        self.assertEqual(self.world.stage(self.batch), "merge")
        self.assertEqual(len(self.merges()), 1)
        told = str(self.world.ask("GET", "requests/cart/explain")["batches"])
        reason = f"factory approved: tests.result and evidence.result passed on {commit(9)[:12]}"
        self.assertIn(f"approval.answer is approve ({reason})", told)
        self.assertIn(f"'outcome': '{reason}'", told)

    def test_without_the_setting_a_person_is_asked_as_before(self) -> None:
        self.start(approves_itself=False)
        self.reach_approval()
        (question,) = self.world.ask("GET", "questions")["items"]
        self.assertEqual((question["purpose"], question["subject"]), ("approve_batch", self.batch))
        self.assertEqual(self.world.stage(self.batch), "approval")
        self.assertEqual(self.merges(), [])
        outcomes = self.world.rows("SELECT outcome FROM decisions WHERE action_key LIKE '%ask_person%'")
        self.assertEqual([row["outcome"] for row in outcomes], ["asked"])

    def test_a_check_that_did_not_pass_on_the_commit_leaves_the_question_to_a_person(self) -> None:
        self.start(approves_itself=True)
        self.world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE facts SET basis = ? WHERE key = ?", (commit(8), f"{self.batch}/tests.result")
            )
        )
        self.reach_approval()
        (question,) = self.world.ask("GET", "questions")["items"]
        self.assertEqual(question["subject"], self.batch)
        self.assertEqual((self.world.stage(self.batch), self.merges()), ("approval", []))
        told = str(self.world.ask("GET", "requests/cart/explain")["batches"])
        self.assertIn(f"asked: tests.result is passed on {commit(8)[:12]}", told)


class FailedChecksTest(unittest.TestCase):
    def test_each_check_must_have_passed_on_the_commit_shown(self) -> None:
        here, other = "a" * 40, "b" * 40
        passed = {name: Fact("passed", basis=here) for name in CHECKS}
        self.assertEqual(failed_checks(passed, here), [])
        cases = (
            ({"tests.result": Fact("failed", basis=here)}, "tests.result is failed on aaaaaaaaaaaa"),
            ({"evidence.result": Fact("passed", basis=other)}, "evidence.result is passed on bbbbbbbbbbbb"),
            ({"tests.result": Fact(status=FactStatus.ABSENT)}, "tests.result is missing"),
        )
        for changed, expected in cases:
            self.assertEqual(failed_checks({**passed, **changed}, here), [expected])
        self.assertEqual(failed_checks({}, here), [f"{name} is missing" for name in CHECKS])


if __name__ == "__main__":
    unittest.main()

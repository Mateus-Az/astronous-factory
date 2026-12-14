"""What people do to a running factory: send requests, change the configuration, pause and drain; and what is kept."""

import logging
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

from astronous.config import load
from astronous.coordinator.api import Reply, Role
from astronous.coordinator.database import Database
from astronous.coordinator.retention import remove_old
from astronous.coordinator.store import Store
from astronous.engine.flow_parser import parse_flow
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import FLOW, World, WorldTest, commit, complete_stages

DAY = 86400.0


def make_document(**projects: Any) -> dict[str, Any]:
    project = {
        "repository": "ssh://git.example/web-shop.git",
        "gates": dict.fromkeys(("gate", "tests", "evidence"), "fast"),
    }
    return {
        "version": 1,
        "factory": {
            "listen": "127.0.0.1:7410",
            "secrets": {"worker": "worker", "operator": "operator"},
            "limits": {"agents": 4, "queued_requests": 100},
        },
        "people": {
            name: ["owner"] for name in ("approve_batch", "answer_request", "enable_account", "spend")
        },
        "adapters": {"events": {"start": ["agent-cli", "run"], "events": "none", "input": "stdin"}},
        "providers": {
            "provider-a": {"adapter": "events", "models": ["model-large"], "limits": {"agents": 4}}
        },
        "accounts": {
            "account-a": {
                "provider": "provider-a",
                "enabled": True,
                "home": "~/.agent-a",
                "machines": ["machine-a"],
                "limits": {"agents": 4},
            }
        },
        "machines": {"machine-a": {"capacity": {"agent": 4, "cpu": 8}, "reference": True}},
        "gates": {"fast": {"steps": {"check": ["check"]}, "uses": {"cpu": 1}, "timeout": "10m"}},
        "flows": {"standard": {"builtin": "standard"}},
        "projects": {
            "web-shop": {
                **project,
                "flow": "standard",
                "base": "origin/main",
                "weight": 1,
                "limits": {"agents": 4},
            },
            **projects,
        },
        "rules": {"state": {"stages": complete_stages()}},
    }


class ConfiguredWorldTest(WorldTest):
    """A factory started from a real `astronous.yaml`."""

    def setUp(self) -> None:
        super().setUp()
        for name in ("worker", "operator"):
            path = self.folder / name
            path.write_text(f"secret-of-the-{name}", encoding="utf-8")
            path.chmod(0o600)
        self.document = make_document()
        self.world = World(self.folder, load(self.write()).configuration)
        self.addCleanup(lambda: self.world.stop())

    def write(self) -> Path:
        path = self.folder / "astronous.yaml"
        path.write_text(yaml.safe_dump(self.document), encoding="utf-8")
        return path

    def reload(self) -> Reply:
        self.write()
        return self.world.call(Role.OPERATOR, "POST", "config/reload", {"by": "owner"})


class ReloadTest(ConfiguredWorldTest):
    def test_reload_keeps_running_work(self) -> None:
        worker = self.world.join()
        for name in ("one", "two"):
            self.world.request(name)
        self.world.run()
        jobs = worker.claim()
        self.document["factory"]["limits"]["agents"] = 1
        self.assertEqual(self.reload().status, 200)
        self.world.request("three")
        self.world.run()
        self.assertEqual(worker.sync()["stop"], [])
        self.assertEqual(worker.claim(), [])
        self.assertEqual(len(jobs), 2)
        status = self.world.ask("GET", "status")
        self.assertEqual(status["agents"], {"used": 2, "limit": 1})

    def test_removing_a_busy_account_is_refused(self) -> None:
        worker = self.world.join()
        self.world.request("one")
        self.world.run()
        worker.claim()
        self.document["accounts"]["account-b"] = self.document["accounts"].pop("account-a")
        reply = self.reload()
        self.assertEqual((reply.status, reply.body["error"]["code"]), (409, "busy"))
        self.assertIn("account-a", self.world.runtime.active.configuration.accounts)

    def test_broken_file_changes_nothing_and_names_every_problem(self) -> None:
        before = self.world.runtime.active
        self.document["projects"]["web-shop"]["flow"] = "standart"
        self.document["gates"]["fast"]["timeout"] = "soon"
        reply = self.reload()
        self.assertEqual(reply.status, 400)
        self.assertIn("standart", reply.body["error"]["message"])
        self.assertIn("soon", reply.body["error"]["message"])
        self.assertIs(self.world.runtime.active, before)

    def test_changed_flow_waits_for_a_person_even_across_a_restart(self) -> None:
        old = self.world.runtime.active.flows["web-shop"].hash
        self.document["flows"]["quick"] = {"extends": "standard", "limits": {"reworks": 1}}
        self.document["projects"]["web-shop"]["flow"] = "quick"
        self.assertEqual(self.reload().status, 200)
        new = self.world.runtime.active.configuration.flows["quick"].hash
        self.assertNotEqual(new, old)
        self.assertEqual(self.world.runtime.active.flows["web-shop"].hash, old)
        self.world.stop()
        self.world.configuration = load(self.folder / "astronous.yaml").configuration
        self.world.start()
        self.assertEqual(self.world.runtime.active.flows["web-shop"].hash, old)
        self.world.ask("POST", f"flows/{new}/activate", {"by": "owner"})
        self.assertEqual(self.world.runtime.active.flows["web-shop"].limits.reworks, 1)

    def test_a_changed_flow_that_nobody_activated_is_told_once(self) -> None:
        self.world.run()
        self.assertEqual(self.flow_alerts(), [])
        self.document["flows"]["quick"] = {"extends": "standard", "limits": {"reworks": 1}}
        self.document["projects"]["web-shop"]["flow"] = "quick"
        for _ in range(2):
            self.assertEqual(self.reload().status, 200)
            self.world.run()
        (alert,) = self.flow_alerts()
        self.assertEqual((alert["rule"], alert["subject"]), ("W8", "flow/web-shop"))
        self.assertIn("astronous activate quick", alert["reason"])

    def flow_alerts(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = self.world.ask("GET", "events", wait_s="0")["items"]
        return [item for item in items if item["rule"] == "W8"]

    def test_flow_without_the_stage_of_open_work_is_not_activated(self) -> None:
        self.world.request("one")
        self.world.run()
        self.world.runtime.store.change(
            lambda change: change.connection.execute("UPDATE subjects SET stage = 'polish'")
        )
        new = self.world.runtime.active.configuration.flows["standard"].hash
        reply = self.world.call(Role.OPERATOR, "POST", f"flows/{new}/activate", {"by": "owner"})
        self.assertEqual((reply.status, reply.body["error"]["code"]), (409, "stage_missing"))


class PeopleTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()

    def test_full_queue_refuses_with_a_reason(self) -> None:
        configuration = self.world.configuration
        self.world.runtime.active = replace(
            self.world.runtime.active,
            configuration=replace(configuration, factory=replace(configuration.factory, queued_requests=1)),
        )
        self.world.request("one")
        body = {"project": "web-shop", "title": "two", "text": "x", "done_when": "y"}
        reply = self.world.call(Role.OPERATOR, "POST", "requests", body)
        self.assertEqual((reply.status, reply.body["error"]["code"]), (429, "queue_full"))

    def test_hostile_names_are_refused_and_hostile_text_is_kept_as_text(self) -> None:
        good = {"project": "web-shop", "title": "two", "text": "x", "done_when": "y"}
        for changes in (
            {"request_id": "../x"},
            {"request_id": "-rf"},
            {"extra": 1},
            {"areas": "ui"},
            {"title": " "},
        ):
            reply = self.world.call(Role.OPERATOR, "POST", "requests", {**good, **changes})
            self.assertEqual(reply.status, 400, changes)
        text = "'; DROP TABLE jobs; -- $(rm) \n../"
        self.world.request("one", text=text, areas=[text])
        worker = self.world.join()
        spec = only_job(self, self.world, worker)["spec"]
        self.assertEqual(spec["input"]["text"], text)
        self.assertEqual(spec["workspace"]["branch"], "astronous/one")

    def test_stale_cancellation_is_refused(self) -> None:
        self.world.request("one")
        version = self.world.ask("GET", "requests/one")["version"]
        self.world.join()
        self.world.run()
        body = {"version": version, "reason": "not needed"}
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", "requests/one/cancel", body).status, 409)

    def test_paused_account_waits_for_a_person(self) -> None:
        worker = self.world.join()
        self.world.ask("POST", "accounts/account-a/pause", {"by": "owner", "reason": "holiday"})
        self.world.request("one")
        self.world.run()
        self.assertEqual(worker.claim(), [])
        self.assertEqual(self.world.ask("GET", "status")["accounts"][0]["state"], "paused")
        self.world.ask("POST", "accounts/account-a/resume", {"by": "owner"})
        self.assertEqual(only_job(self, self.world, worker)["spec"]["account"], "account-a")

    def test_lost_login_stays_paused_until_a_person_resumes_it(self) -> None:
        worker = self.world.join()
        self.world.request("one")
        worker.finish(only_job(self, self.world, worker), "login")
        self.world.now += 30 * DAY
        worker.sync()
        self.world.run()
        self.assertEqual(worker.claim(), [])
        self.assertEqual(self.world.ask("GET", "status")["accounts"][0]["reason"], "login")

    def test_draining_machine_finishes_its_work_and_takes_no_more(self) -> None:
        worker = self.world.join()
        self.world.request("one")
        job = only_job(self, self.world, worker)
        self.world.ask("POST", "machines/machine-a/drain", {"by": "owner"})
        self.world.request("two")
        self.world.run()
        self.assertEqual(worker.claim(), [])
        self.assertEqual(
            worker.finish(job, commit=commit(1), output={"status": "delivered"})["accepted"], [job["key"]]
        )

    def test_message_reaches_the_running_agent_until_it_is_read(self) -> None:
        worker = self.world.join()
        self.world.request("one")
        job = only_job(self, self.world, worker)
        for _ in range(16):
            self.world.now += 600
            worker.sync()
            self.world.run()
        messages = worker.sync()["messages"]
        self.assertEqual([item["key"] for item in messages], [job["key"]])
        self.assertIn("Deliver what is ready", messages[0]["text"])
        self.assertEqual(worker.sync(receipts=[messages[0]["id"]])["messages"], [])

    def test_agents_whose_requests_collide_hear_it_once_with_the_files(self) -> None:
        worker = self.world.join()
        for name in ("cart", "login"):
            self.world.request(name, areas=[name])
        self.world.run()
        jobs = {job["spec"]["subject"]: job for job in worker.claim()}
        pair = {"requests": ["request/cart", "request/login"], "files": ["src/cart.py"]}
        with_base = {"requests": ["request/login"], "files": ["src/login.py"]}
        for basis, value in (("one", [pair]), ("two", [pair, with_base]), ("three", [])):
            fact = {"key": "repository/web-shop/collision.open", "value": value, "basis": basis}
            worker.sync(facts=[fact])
            self.world.run()
        texts = {
            subject: [item["text"] for item in worker.sync()["messages"] if item["key"] == job["key"]]
            for subject, job in jobs.items()
        }
        self.assertEqual(len(texts["request/cart"]), 1)
        self.assertIn("- request/login: src/cart.py", texts["request/cart"][0])
        self.assertIn("- request/cart: src/cart.py\n- the base: src/login.py", texts["request/login"][1])

    def test_request_pages_do_not_skip_or_repeat(self) -> None:
        for number in range(150):
            self.world.request(f"r{number:03d}")
        first = self.world.ask("GET", "requests")
        second = self.world.ask("GET", "requests", after=first["next"])
        names = [item["id"] for item in (*first["items"], *second["items"])]
        self.assertEqual(names, [f"r{number:03d}" for number in range(150)])
        self.assertIsNone(second["next"])


class BatchTest(WorldTest):
    def test_group_that_failed_without_a_culprit_waits_for_another_base(self) -> None:
        world = self.make_world()
        worker = world.join()
        observe_base(worker)
        world.request("one")
        worker.finish(only_job(self, world, worker), commit=commit(1), output={"status": "delivered"})
        worker.finish(only_job(self, world, worker))
        worker.finish(only_job(self, world, worker), output={"verdict": "approve"})
        worker.finish(only_job(self, world, worker), commit=commit(9))
        worker.finish(only_job(self, world, worker), "exit", output={"reason": "red"})
        isolate = only_job(self, world, worker)
        self.assertEqual(isolate["spec"]["kind"], "isolate")
        reason = "the base fails without any member\nFAIL: test_price"
        worker.finish(isolate, output={"result": "base_broken", "reason": reason})
        world.run()
        self.assertEqual(world.stage("request/one"), "batch")
        self.assertEqual(
            world.rows("SELECT count(*) AS total FROM subjects WHERE kind = 'batch'")[0]["total"], 1
        )
        observe_base(worker, "c" * 40)
        self.assertEqual(only_job(self, world, worker)["spec"]["subject"], "batch/b-2")

    def test_base_that_fails_is_told_once_and_can_be_tried_again(self) -> None:
        world = self.make_world()
        worker = world.join()
        observe_base(worker)
        world.request("one")
        worker.finish(only_job(self, world, worker), commit=commit(1), output={"status": "delivered"})
        worker.finish(only_job(self, world, worker))
        worker.finish(only_job(self, world, worker), output={"verdict": "approve"})
        reason = "the base fails without any member\nFAIL: test_price"

        def fail_the_base() -> list[str]:
            worker.finish(only_job(self, world, worker), "exit", output={"reason": "red"})
            isolate = only_job(self, world, worker)
            worker.finish(isolate, output={"result": "base_broken", "reason": reason})
            for _ in range(3):
                world.run()
                world.now += 400
                worker.sync()
            return [
                item["reason"]
                for item in world.ask("GET", "events")["items"]
                if item["action"].startswith("alert:base")
            ]

        (told,) = fail_the_base()
        self.assertIn("FAIL: test_price", told)
        for shown in (
            world.ask("GET", "requests/one")["reason"],
            world.ask("GET", "requests/one/explain")["held"],
            world.ask("GET", "status")["oldest_wait"]["reason"],
        ):
            self.assertIn(f"held: the base {'b' * 12} fails without any member", shown)
            self.assertIn("astronous resume project web-shop", shown)
        sent = world.ask("POST", "projects/web-shop/resume", {"by": "maintainer"})
        self.assertEqual(sent["released"], 1)
        self.assertEqual(world.ask("GET", "requests/one/explain")["held"], "")
        self.assertEqual(len(fail_the_base()), 2)

    def test_group_that_waits_does_not_hold_the_next_one_back(self) -> None:
        train = {"max_isolated_batch": 1, "max_lanes": 1}
        world = self.make_world(rules={"state": {"stages": complete_stages()}, "merge_train": train})
        worker = world.join()
        for number, name in enumerate(("one", "two"), 1):
            world.request(name)
            for _ in range(3):
                world.run()
                for job in worker.claim():
                    if job["spec"]["subject"] == f"request/{name}":
                        head = commit(number) if job["spec"].get("role") == "builder" else ""
                        output = {"status": "delivered", "verdict": "approve"}
                        worker.finish(job, output=output, commit=head)
        world.run()
        assemble = next(
            job for job in (*worker.held.values(), *worker.claim()) if job["spec"]["job"] == "assemble"
        )
        worker.finish(assemble, "exit", output={"reason": "red"})
        worker.finish(only_job(self, world, worker), output={"result": "base_broken"})
        following = only_job(self, world, worker)["spec"]
        self.assertEqual([member["id"] for member in following["members"]], ["request/two"])

    def test_culprit_goes_back_and_its_neighbour_stays(self) -> None:
        self._blame_one_of_two(0, "build")

    def test_culprit_returned_too_often_does_not_hold_its_batch(self) -> None:
        self._blame_one_of_two(2, "escalated")

    def _blame_one_of_two(self, returns: int, blamed: str) -> None:
        world = self.make_world(
            rules={"state": {"stages": complete_stages()}, "merge_train": {"max_isolated_batch": 2}}
        )
        worker = world.join()
        observe_base(worker)
        for name in ("one", "two"):
            world.request(name)
        heads = {"request/one": commit(1), "request/two": commit(2)}
        for _ in range(3):
            world.run()
            for job in worker.claim():
                spec = job["spec"]
                if spec.get("role") == "builder":
                    worker.finish(job, output={"status": "delivered"}, commit=heads[spec["subject"]])
                else:
                    worker.finish(job, output={"verdict": "approve"})
        assemble = only_job(self, world, worker)
        members = [member["id"] for member in assemble["spec"]["members"]]
        self.assertEqual(sorted(members), ["request/one", "request/two"])
        worker.finish(assemble, "exit", output={"reason": "conflict"})
        world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE subjects SET record = json_set(record, '$.request.reworks', ?) WHERE id = 'request/two'",
                (returns,),
            )
        )
        worker.finish(only_job(self, world, worker), output={"result": "found", "culprits": ["request/two"]})
        world.run()
        self.assertEqual(world.stage("batch/b-1"), "closed")
        self.assertEqual((world.stage("request/one"), world.stage("request/two")), ("batch", blamed))
        self.assertEqual(
            world.rows("SELECT batch FROM subjects WHERE id = 'request/one'"), [{"batch": "batch/b-2"}]
        )


class KeepingTest(WorldTest):
    def test_only_old_records_and_unshared_evidence_are_removed(self) -> None:
        world = self.make_world()
        world.request("one")
        world.run()
        store = world.runtime.store
        job = "INSERT INTO jobs (key, subject, kind, slot, entry, basis, number, status, created_at) VALUES (?, ?, 'run', '', 1, '', 1, 'finished', 0)"
        shot = "INSERT INTO evidence VALUES (?, 'a.png', 'wide', ?, 1, '')"
        ended = "INSERT INTO subjects (id, kind, project, profile, stage, since, ended, record) VALUES (?, 'request', 'web-shop', '', 'main', ?, 1, '{}')"

        def prepare(change: Any) -> None:
            for name, since in (("request/old", world.now), ("request/fresh", world.now + 30 * DAY)):
                change.connection.execute(ended, (name, since))
                change.connection.execute(job, (f"{name}/job", name))
            for key, sha256 in (("request/old/job", "a"), ("request/fresh/job", "b")):
                change.connection.execute(shot, (key, sha256 * 64))
            change.connection.execute(
                "INSERT INTO evidence VALUES ('request/old/job', 'b.png', 'wide', ?, 1, '')", ("b" * 64,)
            )

        store.change(prepare)
        self.assertEqual(store.change(remove_old), (0, []))
        world.now += 31 * DAY
        removed, files = store.change(remove_old)
        self.assertGreater(removed, 0)
        self.assertEqual(files, ["a" * 64])
        self.assertEqual(world.rows("SELECT job_key FROM evidence"), [{"job_key": "request/fresh/job"}])
        self.assertEqual(
            (world.rows("SELECT * FROM journal"), world.rows("SELECT * FROM decisions")), ([], [])
        )

    def test_one_broken_record_does_not_stop_the_others(self) -> None:
        world = self.make_world()
        worker = world.join()
        for name in ("bad", "good"):
            world.request(name)
        world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE subjects SET stage = 'nowhere' WHERE id = 'request/bad'"
            )
        )
        with self.assertLogs("astronous.coordinator.cycle", logging.ERROR) as logs:
            world.run()
        self.assertIn("request/bad", logs.output[0])
        self.assertEqual([job["spec"]["subject"] for job in worker.claim()], ["request/good"])


class StoreTest(WorldTest):
    def test_a_failed_command_undoes_only_itself(self) -> None:
        store = Store(Database(self.folder / "state.db", "one"), lambda: 0.0)
        self.addCleanup(store.close)

        def fail(change: Any) -> None:
            change.connection.execute("INSERT INTO meta VALUES ('wrong', '1')")
            raise ValueError("no")

        heard: list[Any] = []
        store.listen(heard.append)
        with self.assertRaises(ValueError):
            store.change(fail)
        store.change(lambda change: change.connection.execute("INSERT INTO meta VALUES ('right', '1')"))
        with store.database.read() as connection:
            names = {row["key"] for row in connection.execute("SELECT key FROM meta")}
        self.assertIn("right", names)
        self.assertNotIn("wrong", names)
        self.assertEqual(len(heard), 1)

    def test_storage_failure_keeps_the_subject_due(self) -> None:
        from astronous.coordinator.errors import StorageError

        world = self.make_world()
        world.join()
        world.run()
        world.request("one")
        with (
            mock.patch.object(world.runtime.store, "change", side_effect=StorageError("full")),
            self.assertRaises(StorageError),
        ):
            world.cycles.run()
        world.run()
        self.assertEqual(world.stage("request/one"), "build")


class FlowHashTest(unittest.TestCase):
    def test_stored_flow_source_reads_back_to_the_same_flow(self) -> None:
        self.assertEqual(parse_flow(FLOW.source), FLOW)


if __name__ == "__main__":
    unittest.main()

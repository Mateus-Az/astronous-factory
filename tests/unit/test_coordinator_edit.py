"""A person changes a queued request instead of cancelling it and sending it again."""

import unittest
from dataclasses import replace
from typing import Any

from astronous.coordinator.api import Reply, Role
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_lessons import LessonCase
from tests.unit.test_coordinator_world import World, WorldTest, make_configuration


class EditTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        configuration = make_configuration(self.folder)
        shop = replace(configuration.projects["web-shop"], profiles={"ui": ("src/ui/*",)})
        projects = {**configuration.projects, "web-shop": shop}
        self.world = World(self.folder, replace(configuration, projects=projects))
        self.addCleanup(lambda: self.world.stop())
        self.world.request("cart")
        self.world.request("menu")

    def edit(self, name: str, **changes: Any) -> Reply:
        version = self.world.ask("GET", f"requests/{name}")["version"]
        body = {"version": version, "by": "ana", **changes}
        return self.world.call(Role.OPERATOR, "POST", f"requests/{name}/edit", body)

    def profile(self, name: str) -> str:
        query = "SELECT profile FROM subjects WHERE id = ?"
        return str(self.world.rows(query, f"request/{name}")[0]["profile"])

    def test_the_next_job_follows_the_edited_fields(self) -> None:
        changes = {"areas": ["src/ui/cart.py"], "done_when": "it adds", "risk": "high", "text": "add"}
        self.assertEqual(self.edit("cart", depends_on=["menu"], **changes).status, 200)
        shown = self.world.ask("GET", "requests/cart")
        self.assertEqual((shown["depends_on"], shown["risk"]), (["menu"], "high"))
        self.assertEqual(self.profile("cart"), "web-shop/ui")
        worker = self.world.join()
        observe_base(worker)
        job = only_job(self, self.world, worker)
        self.assertEqual(job["spec"]["subject"], "request/menu", "cart waits for menu now")
        self.assertEqual(self.edit("cart", depends_on=[]).status, 200)
        given = only_job(self, self.world, worker)["spec"]["input"]
        self.assertEqual(
            (given["areas"], given["done_when"], given["text"]), (["src/ui/cart.py"], "it adds", "add")
        )

    def test_why_shows_the_edit_and_its_author_and_replay_still_agrees(self) -> None:
        self.world.run()
        self.edit("cart", risk="high")
        self.world.run()
        (found,) = [
            item for item in self.world.ask("GET", "requests/cart/explain")["items"] if item["rule"] == "edit"
        ]
        self.assertEqual((found["reason"], found["facts"]), ("ana changed risk", ["risk = 'high'"]))
        again = self.world.ask("GET", "requests/cart/replay")["items"]
        self.assertTrue(again and all(item["same"] for item in again), again)

    def test_an_edit_is_refused_once_work_was_ordered(self) -> None:
        worker = self.world.join()
        observe_base(worker)
        self.world.run()
        reply = self.edit("cart", risk="high")
        self.assertEqual((reply.status, reply.body["error"]["code"]), (409, "started"))
        self.assertIn("already started", reply.body["error"]["message"])

    def test_a_request_back_in_the_queue_after_work_is_not_edited(self) -> None:
        worker = self.world.join()
        observe_base(worker)
        self.world.run()
        jobs = worker.claim()
        self.world.ask("POST", "projects/web-shop/pause", {"by": "ana"})
        for job in jobs:
            worker.finish(job, output={"status": "blocked", "question": "which cart?"})
        self.world.run()
        for question in self.world.ask("GET", "questions")["items"]:
            path = f"questions/{question['id'].replace('/', '%2F')}/answer"
            self.world.ask("POST", path, {"answer": "retry", "by": "owner", "basis": question["basis"]})
        self.world.run()
        self.assertEqual(self.world.stage("request/cart"), "queue")
        self.assertEqual(self.edit("cart", risk="high").status, 409)

    def test_a_wrong_edit_changes_nothing(self) -> None:
        self.edit("menu", depends_on=["cart"])
        before = self.world.ask("GET", "requests/cart")
        for changes in (
            {"depends_on": ["menu"]},
            {"depends_on": ["cart"]},
            {"depends_on": ["ghost"]},
            {"risk": "enormous"},
            {"done_when": " "},
            {"priority": 3},
            {},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.edit("cart", **changes).status, 400)
        stale = {"version": before["version"] - 1, "by": "ana", "risk": "high"}
        reply = self.world.call(Role.OPERATOR, "POST", "requests/cart/edit", stale)
        self.assertEqual(reply.status, 409)
        self.assertEqual(self.world.ask("GET", "requests/cart"), before)


class EditedLessonTest(LessonCase):
    def test_the_next_agent_gets_the_lessons_of_the_new_areas(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        self.confirm(self.store.lessons()[0])
        self.world.ask("POST", "projects/web-shop/pause", {"by": "ana"})
        self.world.request("later", areas=["docs/readme.md"])
        version = self.world.ask("GET", "requests/later")["version"]
        body = {"version": version, "by": "ana", "areas": ["shop/cart.py"]}
        self.world.ask("POST", "requests/later/edit", body)
        self.world.ask("POST", "projects/web-shop/resume", {"by": "ana"})
        self.world.run()
        given = {job["spec"]["subject"]: job["spec"]["input"] for job in self.worker.claim()}
        self.assertIn("lessons", given["request/later"])


if __name__ == "__main__":
    unittest.main()

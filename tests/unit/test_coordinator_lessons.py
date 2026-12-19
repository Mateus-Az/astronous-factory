"""Lessons on the path that runs: what is sent back proposes one, a person confirms it, and the next agent reads it."""

import json
import os
import sqlite3
import unittest
from dataclasses import asdict
from typing import Any

from astronous.coordinator.confirmed_lessons import find_lessons
from astronous.coordinator.lesson_keeper import LessonKeeper
from astronous.coordinator.rejections import from_check
from astronous.knowledge.lessons import service as lessons
from astronous.knowledge.lessons.model import Lesson
from astronous.knowledge.lessons.settings import build_settings
from astronous.knowledge.lessons.store import Store
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest, commit, complete_stages

RED = {"reason": "exit: check\nran 12 tests\nFAIL: test_total expected 103\n"}
FINDING = {"file": "shop/cart.py", "line": 5, "problem": "an empty cart raises", "fix": "return zero"}


def delivered(*files: str) -> dict[str, Any]:
    return {"status": "delivered", "files": list(files)}


class LessonCase(WorldTest):
    rules: dict[str, Any] = {}

    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world(rules={"state": {"stages": complete_stages()}, **self.rules})
        self.home = self.folder / "home"
        self.store = Store(self.home / "lessons")
        self.keeper = LessonKeeper(self.world.runtime, self.home, lambda: self.world.now)
        self.worker = self.world.join()
        observe_base(self.worker)

    def next_job(self) -> dict[str, Any]:
        return only_job(self, self.world, self.worker)

    def build(self, number: int, *files: str, **values: Any) -> dict[str, Any]:
        job = self.next_job()
        self.worker.finish(job, commit=commit(number), output=delivered(*files), **values)
        return job

    def build_red(self, number: int) -> dict[str, Any]:
        """Deliver a change of the cart that the gate refuses, and let the keeper learn from it."""
        job = self.build(number, "shop/cart.py")
        self.worker.finish(self.next_job(), "exit", output=RED)
        self.keeper.look()
        return job

    def confirm(self, lesson: Lesson) -> None:
        self.world.now += 1
        lessons.mark(self.store, lesson.id, "active", self.world.now, None, None)
        self.keeper.look()


class ProposalTest(LessonCase):
    def test_a_red_gate_proposes_a_lesson_about_the_changed_files(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        (lesson,) = self.store.lessons()
        self.assertEqual((lesson.state, lesson.files), ("proposal", ("shop/cart.py",)))
        self.assertIn("FAIL: test_total", lesson.rule)

    def test_a_proposal_records_the_project_of_the_request(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        (lesson,) = self.store.lessons()
        self.assertEqual(lesson.project, "web-shop")

    def test_the_same_red_test_again_is_the_same_lesson(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        self.build_red(2)
        (lesson,) = self.store.lessons()
        self.assertEqual(lesson.occurrences, 2)

    def test_each_finding_of_a_review_proposes_one_about_its_own_file(self) -> None:
        self.world.request("cart")
        self.build(1, "shop/cart.py", "shop/label.py")
        self.worker.finish(self.next_job())
        other = {**FINDING, "file": "shop/label.py", "fix": "name the currency"}
        self.worker.finish(self.next_job(), output={"verdict": "changes", "findings": [FINDING, other]})
        self.keeper.look()
        found = {lesson.rule: lesson.files for lesson in self.store.lessons()}
        rules = ("an empty cart raises: return zero", "an empty cart raises: name the currency")
        self.assertEqual(found, dict(zip(rules, (("shop/cart.py",), ("shop/label.py",)), strict=True)))

    def test_the_note_of_a_person_proposes_one_and_a_bare_answer_does_not(self) -> None:
        for name, note in (("cart", "Never round twice."), ("label", "")):
            self.world.request(name)
            self.build(1, f"shop/{name}.py")
            self.worker.finish(self.next_job())
            self.worker.finish(self.next_job(), output={"verdict": "unsure", "findings": ["hard to say"]})
            self.world.run()
            (question,) = self.world.ask("GET", "questions")["items"]
            body = {"answer": "retry", "by": "owner", "basis": question["basis"], "note": note}
            self.world.ask("POST", f"questions/{question['id'].replace('/', '%2F')}/answer", body)
            self.worker.finish(self.next_job(), "launch", output={"reason": "no disk"})
        self.keeper.look()
        self.assertEqual([lesson.rule for lesson in self.store.lessons()], ["Never round twice."])

    def test_a_failure_of_the_machine_and_a_passed_check_propose_nothing(self) -> None:
        self.world.request("cart")
        self.build(1, "shop/cart.py")
        self.worker.finish(self.next_job())
        self.worker.finish(self.next_job(), "launch", output=RED)
        self.keeper.look()
        self.assertEqual(self.store.lessons(), ())

    def test_numbers_and_folders_do_not_make_another_cause(self) -> None:
        first = from_check("gate", "a", "exit: t\nFAIL at /tmp/x1/cart.py:12 got 103", ["cart.py"])
        second = from_check("gate", "b", "exit: t\nFAIL at /tmp/x2/cart.py:15 got 7", ["cart.py"])
        self.assertEqual(first[0]["id"], second[0]["id"])

    def test_temporary_folders_of_windows_are_taken_out_of_the_name_too(self) -> None:
        told = "exit: t\nFAIL at {place}\\cart.py:12"
        names = {
            from_check("gate", "a", told.format(place=place), ["cart.py"])[0]["id"]
            for place in (r"C:\Temp\x1", r"D:\Temp\y\x2")
        }
        self.assertEqual(len(names), 1)


class ConfirmedLessonTest(LessonCase):
    def test_only_a_confirmed_lesson_reaches_the_next_agent_of_the_same_files(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        self.assertNotIn("lessons", self.next_job()["spec"]["input"])
        self.confirm(self.store.lessons()[0])
        self.world.request("total", areas=["shop/**"])
        self.world.request("page", areas=["site/**"])
        self.world.run()
        given = {
            job["spec"]["subject"]: job["spec"]["input"].get("lessons", []) for job in self.worker.claim()
        }
        self.assertIn("FAIL: test_total", given["request/total"][0]["rule"])
        self.assertEqual(given["request/page"], [])

    def test_a_lesson_confirmed_within_one_tick_of_the_file_clock_still_reaches_the_next_agent(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        file = self.home / "lessons" / "lessons.yaml"
        tick = file.stat().st_mtime_ns
        self.world.now += 1
        lessons.mark(self.store, self.store.lessons()[0].id, "active", self.world.now, None, None)
        os.utime(file, ns=(tick, tick))
        self.keeper.look()
        self.next_job()
        self.world.request("total", areas=["shop/**"])
        self.world.run()
        (job,) = self.worker.claim()
        self.assertIn("FAIL: test_total", job["spec"]["input"]["lessons"][0]["rule"])

    def test_a_lesson_after_which_the_same_failure_comes_back_shows_in_the_audit(self) -> None:
        self.world.request("cart", areas=["shop/**"])
        self.build_red(1)
        self.confirm(self.store.lessons()[0])
        for number in (2, 3):
            self.build_red(number)
            if number == 2:
                self.answer_retry_when_asked()
        report = lessons.audit_store(self.store, build_settings({}), self.world.now)
        self.assertEqual(report.ineffective, (self.store.lessons()[0].id,))

    def answer_retry_when_asked(self) -> None:
        self.world.run()
        for question in self.world.ask("GET", "questions")["items"]:
            body = {"answer": "retry", "by": "owner", "basis": question["basis"]}
            self.world.ask("POST", f"questions/{question['id'].replace('/', '%2F')}/answer", body)

    def test_a_conversation_that_goes_on_is_told_which_lessons_it_knows(self) -> None:
        self.world.request("cart", areas=["shop/**"])
        self.build_red(1)
        self.confirm(self.store.lessons()[0])
        self.build(2, "shop/cart.py", session="talk-1")
        self.worker.finish(self.next_job())
        self.worker.finish(self.next_job(), output={"verdict": "changes", "findings": [FINDING]})
        self.answer_retry_when_asked()
        (lesson,) = self.next_job()["spec"]["input"]["lessons"]
        self.assertTrue(lesson["given"])


class TopicLessonTest(LessonCase):
    def learn(self, **values: Any) -> str:
        raw = {
            "title": "A rule with no file",
            "symptom": "the rule was learned outside a file",
            "rule": "Measure twice before reporting a cost.",
            "level": "warning",
            "files": [],
            "minutes": 5,
            **values,
        }
        return lessons.register(self.store, raw, build_settings({}), self.world.now).lesson_id

    def delivered(self) -> set[str]:
        return {item["id"] for item in self.next_job()["spec"]["input"].get("lessons", [])}

    def test_a_lesson_about_the_role_or_the_profile_reaches_a_job_with_no_file_in_common(self) -> None:
        self.world.request("cart")
        role = self.learn(topics=["builder"], source_id="note:1")
        profile = self.learn(topics=["default"], source_id="note:2")
        self.keeper.look()
        self.assertEqual(self.delivered(), {role, profile})

    def test_a_lesson_whose_text_mentions_the_profile_or_role_is_not_delivered(self) -> None:
        self.world.request("cart")
        self.learn(
            files=["docs/manual.md"],
            topics=[],
            rule="Keep the default timeout of the builder.",
            source_id="note:1",
        )
        self.keeper.look()
        self.assertEqual(self.delivered(), set())

    def test_a_lesson_about_a_machine_reaches_only_the_job_on_that_machine(self) -> None:
        self.world.request("cart")
        here = self.learn(topics=["catalog-a"], environments=["machine-a"], source_id="note:1")
        self.learn(topics=["catalog-b"], environments=["machine-b"], source_id="note:2")
        self.keeper.look()
        self.assertEqual(self.delivered(), {here})


class SettingsTest(LessonCase):
    rules = {"lessons": {"collect": False}}

    def test_nothing_is_proposed_when_a_person_turned_it_off(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        self.assertEqual(self.store.lessons(), ())


class LimitTest(LessonCase):
    rules = {"lessons": {"max_proposals": 1}}

    def test_proposals_stop_when_nobody_looks_at_them(self) -> None:
        self.world.request("cart")
        self.build_red(1)
        self.build(2, "shop/cart.py")
        self.worker.finish(self.next_job())
        self.worker.finish(self.next_job(), output={"verdict": "changes", "findings": [FINDING]})
        self.keeper.look()
        self.assertEqual(len(self.store.lessons()), 1)


if __name__ == "__main__":
    unittest.main()


class BriefingProjectTest(unittest.TestCase):
    def find(self, project: str, restricted: bool) -> list[str]:
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
        settings = build_settings({}).search
        legacy = lesson_of("legacy", "")
        own = lesson_of("own", "web-shop")
        other = lesson_of("other", "vault")
        value = json.dumps({"search": asdict(settings), "lessons": [asdict(x) for x in (legacy, own, other)]})
        connection.execute("INSERT INTO meta VALUES ('lessons', ?)", (value,))
        found = find_lessons(connection, ["shop/cart.py"], project=project, restricted=restricted)
        return sorted(item["id"] for item in found)

    def test_a_briefing_holds_only_the_lessons_of_its_project_and_unowned_ones_if_unrestricted(self) -> None:
        self.assertEqual(self.find("web-shop", False), ["legacy", "own"])
        self.assertEqual(self.find("web-shop", True), ["own"])
        self.assertEqual(self.find("vault", True), ["other"])


def lesson_of(name: str, project: str) -> Lesson:
    return Lesson(
        id=name,
        title=name,
        symptom="s",
        rule=f"rule {name}",
        level="warning",
        files=("shop/**",),
        topics=(),
        environments=(),
        state="active",
        automatic=False,
        created_at=1.0,
        updated_at=1.0,
        applied_at=1.0,
        occurrences=1,
        total_minutes=0.0,
        evidence=(),
        project=project,
    )

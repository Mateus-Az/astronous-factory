"""What messaging, lessons, collision, the loop guard and the reviewers write, read by the next agent."""

import json
import unittest
from dataclasses import replace
from typing import Any

from astronous.common.files import write_json
from astronous.knowledge.lessons import service as lessons
from astronous.knowledge.lessons.settings import load_settings as load_lessons
from astronous.knowledge.lessons.store import Store as LessonStore
from astronous.knowledge.messaging import Draft, MessageStore, Messenger
from astronous.knowledge.messaging import load_settings as load_messaging
from astronous.planning.context_pack.service import PackRequest
from astronous.planning.context_pack.settings import build_settings as build_pack_settings
from astronous.quality.collision import Branch, Notice, plan_notices, scan
from astronous.quality.collision import build_settings as build_collision
from astronous.quality.roles import load_config, validate_output
from astronous.safety.loop_guard import Action, Event, LoopGuard, StateStore
from astronous.safety.loop_guard import load_config as load_guard
from tests.integration.world import CART, FactoryCase

TASKS = [
    {"id": "cart-total", "title": "Cart total", "text": "Add the total.", "areas": ["shop/cart.py"]},
    {"id": "cart-label", "title": "Cart label", "text": "Name the currency.", "areas": ["shop/cart.py"]},
]
LESSON = {
    "title": "Rounding",
    "symptom": "the total was off by one",
    "rule": "Round once, at the end.",
    "level": "warning",
    "files": ["shop/cart.py"],
    "topics": ["total"],
    "source_id": "failure-1",
}


class KnowledgeCase(FactoryCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_project()
        self.worktree = self.open_worktree("cart-total")
        write_json(self.home / "tasks.yaml", {"tasks": TASKS})
        self.messenger = Messenger(MessageStore(self.home / "messaging"), load_messaging(), self.clock)

    def pack(self, mode: str = "build", **options: Any) -> tuple[dict[str, Any], str]:
        return self.write_pack(PackRequest("cart-total", mode=mode), **options)


class MessagingToContextPackTest(KnowledgeCase):
    def test_pack_looks_where_messages_are_written(self) -> None:
        """The default `messages_dir` of context_pack is the inbox that messaging writes."""
        self.messenger.send(Draft("cart-total", "coordinator", "Rebase on the new base."))
        manifest, _ = self.pack()
        self.assertNotIn("no messages directory", " ".join(manifest["warnings"]))

    def test_unread_message_enters_the_pack(self) -> None:
        """Both modules use the field names of messaging."""
        self.messenger.send(Draft("cart-total", "coordinator", "Rebase on the new base."))
        _, text = self.pack(messages_dir="{home}/messaging/inbox/cart-total")
        self.assertIn("Rebase on the new base.", text)

    def test_both_modules_trust_the_same_sender_and_broadcast_name(self) -> None:
        self.assertEqual(load_messaging().trusted_senders, set(build_pack_settings().trusted_senders))
        self.messenger.send(Draft(load_messaging().broadcast, "coordinator", "Freeze."))
        self.assertEqual(
            [message.text for message in self.messenger.read("cart-total").messages], ["Freeze."]
        )

    def test_cancelled_message_never_enters_a_pack_and_one_to_everybody_does(self) -> None:
        sent = self.messenger.send(Draft("cart-total", "coordinator", "Rebase on the new base."))
        self.messenger.send(Draft(load_messaging().broadcast, "coordinator", "Freeze."))
        self.messenger.cancel(sent.message.id, "not needed")
        _, text = self.pack()
        self.assertNotIn("Rebase on the new base.", text)
        self.assertIn("Freeze.", text)


class LessonsToContextPackTest(KnowledgeCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = LessonStore(self.home / "lessons")
        self.settings = load_lessons(self.home / "config" / "lessons.yaml")
        self.lesson_id = lessons.register(self.store, LESSON, self.settings, self.clock()).lesson_id

    def test_pack_looks_where_lessons_are_written(self) -> None:
        """The default `lessons_file` of context_pack is the store of lessons."""
        manifest, _ = self.pack()
        self.assertNotIn("no lessons file", " ".join(manifest["warnings"]))

    def test_active_lesson_enters_the_pack_and_an_archived_one_leaves_it(self) -> None:
        location = {"lessons_file": "{home}/lessons/lessons.yaml"}
        self.assertIn("Round once, at the end.", self.pack(**location)[1])
        lessons.mark(self.store, self.lesson_id, "archived", self.clock(), None, "fixed")
        self.assertNotIn("Round once, at the end.", self.pack(**location)[1])

    def test_lesson_handed_out_in_a_pack_counts_for_the_audit(self) -> None:
        """`audit` needs to know which lessons a pack handed out."""
        self.clock.advance(60)
        self.pack(lessons_file="{home}/lessons/lessons.yaml")
        lessons.record_outcome(self.store, "cart-total", False, [self.lesson_id], self.clock())
        report = lessons.audit_store(self.store, self.settings, self.clock())
        self.assertIn(self.lesson_id, report.effectiveness)


class CollisionToMessagingTest(KnowledgeCase):
    def notices(self, mine: str, theirs: str) -> tuple[Notice, ...]:
        """Scan two branches that change the cart, and plan who must hear about it."""
        other = self.open_worktree("cart-label")
        self.commit(self.worktree, {"shop/cart.py": mine}, "mine")
        self.commit(other, {"shop/cart.py": theirs}, "theirs")
        settings = replace(build_collision({}), compare_with_base=False)
        branches = [Branch("cart-total", self.worktree), Branch("cart-label", other)]
        return plan_notices(scan(branches, settings), (), settings.notice_severity).send

    def deliver(self, notice: Notice) -> None:
        for recipient in notice.recipients:
            draft = Draft(
                recipient,
                "coordinator",
                notice.text,
                subject=notice.topic,
                kind="collision",
                priority="urgent" if notice.urgent else "normal",
                generation=",".join(sorted(notice.keys)),
                replaces_same_subject=True,
            )
            self.messenger.send(draft)

    def test_both_sides_of_a_conflict_must_confirm_one_notice(self) -> None:
        notices = self.notices(
            CART.replace("sum(prices)", "sum(prices) + 5"), CART.replace("sum(prices)", "max(prices)")
        )
        for notice in (*notices, *notices):
            self.deliver(notice)
        for name in ("cart-total", "cart-label"):
            self.assertEqual(len(self.messenger.blocking(name)), 1)
            (message,) = self.messenger.read(name).messages
            self.assertIn("shop/cart.py", message.text)

    def test_notice_about_text_in_any_script_fits_a_message(self) -> None:
        """Both modules count bytes, so evidence in any script fits."""
        wide = "\u4ef7" * 190
        mine, theirs = (
            "".join(f"def text_{n}():\n    return '{mark}{wide}'\n\n\n" for n in range(4)) for mark in "ab"
        )
        notices = self.notices(mine, theirs)
        for notice in notices:
            self.deliver(notice)
        self.assertEqual(len(self.messenger.read("cart-total").messages), len(notices))


class LoopGuardToMessagingTest(KnowledgeCase):
    def test_advice_reaches_the_agent_once_however_often_it_is_given(self) -> None:
        guard = LoopGuard(StateStore(self.home / "loop_guard", self.clock), load_guard(), self.clock)
        event = Event("cart-total", "s1", tool="shell", arguments={"command": "run-tests"}, result="3 failed")
        for _ in range(3):
            guard.record(event)
        verdicts = [guard.check(event), guard.check(event)]
        self.assertEqual({verdict.action for verdict in verdicts}, {Action.WARN})
        for verdict in verdicts:
            subject = f"loop:{verdict.kind}"
            text = f"{verdict.reason}\n{verdict.guidance}"
            self.messenger.send(
                Draft(event.task, "coordinator", text, subject=subject, generation=verdict.action)
            )
        self.assertEqual(len(self.messenger.read("cart-total").messages), 1)

    def test_files_named_in_the_advice_are_the_ones_the_pack_reads(self) -> None:
        guidance, pack = load_guard().guidance, build_pack_settings()
        self.assertIn(pack.blocked_file, guidance["same_error"])
        self.assertIn(pack.notes_file, guidance["no_change"])
        self.assertIn(pack.notes_file, load_guard().notes_files)


class RolesToContextPackTest(KnowledgeCase):
    def test_findings_of_a_review_enter_the_pack_of_the_next_round(self) -> None:
        finding = {
            "severity": "high",
            "reach": "default",
            "file": "shop/cart.py",
            "line": 5,
            "problem": "an empty cart raises",
            "fix": "return zero",
            "anchor_kind": "reproduction",
            "anchor": "subtotal([])",
        }
        answer = json.dumps({"verdict": "CHANGES", "summary": "One defect.", "findings": [finding]})
        result = validate_output(load_config(), "code", f"Review done.\n{answer}")
        self.assertEqual(result.errors, ())
        write_json(self.home / "notes" / "cart-total" / "findings-1.json", result.normalized)
        _, text = self.pack("resume")
        self.assertIn("high shop/cart.py:5 an empty cart raises -> return zero", text)


if __name__ == "__main__":
    unittest.main()

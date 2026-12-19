"""What an agent reads on the path that runs: what is known beside its task, and only what is new when it goes on."""

import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.files import write_text
from astronous.worker.mailbox import Mailbox
from astronous.worker.prompt import WHOLE_CHANGE
from tests.unit import test_worker_jobs as jobs

TASK = {"title": "Add b", "text": "Add b.txt", "done_when": "b exists", "areas": ["shop/**"], "round": 1}
LESSON = {"id": "rounding", "level": "warning", "rule": "Round once, at the end.", "files": ["shop/cart.py"]}


class PackCase(jobs.JobCase):
    identity = jobs.AgentJobTest.identity
    build = jobs.AgentJobTest.build

    def read_prompt(self, script: str = "", **spec: Any) -> str:
        """Start a builder that keeps its prompt and gives no answer; return what it read."""
        self.build('cat >"$(dirname "$ASTRONOUS_OUTPUT")/seen"; ' + script + "exit 3", **spec)
        newest = max(self.root.glob("work/*/outbox/seen"), key=lambda path: path.stat().st_mtime_ns)
        return newest.read_text()


class FirstPromptTest(PackCase):
    def test_a_task_about_which_nothing_is_known_gets_no_pack(self) -> None:
        self.assertNotIn("[[PACK]]", self.read_prompt(input={**TASK, "areas": []}))

    def test_the_files_behind_the_areas_and_the_lessons_are_there_and_the_task_only_once(self) -> None:
        (self.source / "shop").mkdir()
        self.base = self.commit("main", {"shop/cart.py": "c\n", "shop/label.py": "l\n"}, self.base)
        prompt = self.read_prompt(input={**TASK, "lessons": [LESSON]})
        self.assertIn("shop/label.py", prompt)
        self.assertIn("Round once, at the end.", prompt)
        self.assertEqual(prompt.count("Add b.txt"), 1)

    def test_it_reads_who_else_changed_its_files(self) -> None:
        line = "request/label also changed shop/cart.py and is not on the base yet."
        self.assertEqual(self.read_prompt(input={**TASK, "messages": [line]}).count(line), 1)

    def test_the_pack_stays_within_its_limit(self) -> None:
        many = [{**LESSON, "id": f"l-{n}", "rule": f"Rule {n}. " + "x" * 200} for n in range(100)]
        write_text(self.root / "home" / "config" / "context_pack.yaml", "budget_bytes: 2000\n")
        prompt = self.read_prompt(input={**TASK, "lessons": many})
        found = re.search(r"## \[\[PACK\]\].*?<<<DATA-\w+\n(.*?)\nDATA-", prompt, re.DOTALL)
        assert found
        self.assertLessEqual(len(found[1].encode()), 2000)
        self.assertIn("budget", found[1])

    def test_a_new_agent_reads_how_the_last_try_ended_and_what_is_already_changed(self) -> None:
        tip = self.commit("work", {"b.txt": "b\n"}, self.base)
        attempt = {"outcome": "timeout", "reason": "the tests never ended"}
        place = {"start_commit": tip, "expected_base": self.base}
        prompt = self.read_prompt(input={**TASK, "attempts": [attempt]}, workspace=place)
        self.assertIn("the tests never ended", prompt)
        self.assertIn("working tree:\nb.txt\n", prompt)


class MessageCommandTest(PackCase):
    def test_it_shows_a_message_to_an_agent_without_any_variable_of_the_worker(self) -> None:
        prompt = self.read_prompt(input=TASK)
        (command,) = [line for line in prompt.splitlines() if "knowledge.messaging" in line]
        (folder,) = self.root.glob("work/*/outbox/messages")
        Mailbox(time.time).deliver({"id": 1, "text": "the base moved", "priority": "normal"}, folder)
        # The shell is the one of the agent, and it has nothing but a search path and OS basics.
        minimal = {
            name: os.environ[name]
            for name in ("PATH", "SYSTEMROOT", "USERPROFILE", "TEMP", "TMP")
            if name in os.environ
        }
        seen = subprocess.run(
            ["sh", "-c", command],
            env=minimal,
            cwd=self.root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(seen.returncode, 0, seen.stderr)
        self.assertIn("the base moved", seen.stdout)

    def test_a_command_that_cannot_run_is_not_in_the_prompt(self) -> None:
        for broken in ((sys.executable, "-c", "raise SystemExit(1)"), ("program-nobody-has",)):
            with (
                self.subTest(broken),
                mock.patch("astronous.worker.agent_jobs.message_command", return_value=broken),
                self.assertLogs("astronous.worker.agent_jobs", "WARNING"),
            ):
                prompt = self.read_prompt(input=TASK)
                self.assertNotIn("knowledge.messaging", prompt)
                self.assertNotIn("## Messages", prompt)


class NextPromptTest(PackCase):
    def go_on(self, **given: Any) -> tuple[str, str]:
        """Start an agent, then go on with its conversation; return both prompts."""
        first = self.read_prompt('echo \'{"session":"s-1"}\'; ', input=TASK)
        return first, self.read_prompt(session="s-1", input={**TASK, **given})

    def test_a_conversation_that_goes_on_reads_only_what_changed(self) -> None:
        back = {"fact": "gate.result", "value": "failed", "reason": "test_total is red"}
        first, second = self.go_on(round=2, findings=[back])
        self.assertIn("test_total is red", second)
        for known in ("## How to work", "Add b.txt", '{"verdict"'):
            self.assertIn(known, first)
            self.assertNotIn(known, second)
        self.assertLess(len(second), len(first) / 2)

    def test_it_learns_the_new_places_of_its_answer_and_of_its_messages(self) -> None:
        first, second = self.go_on()
        places = [
            set(re.findall(r"\S+[/\\]outbox[/\\](?:output\.json|messages)", text)) for text in (first, second)
        ]
        self.assertEqual([len(found) for found in places], [2, 2])
        self.assertFalse(places[0] & places[1])

    def test_the_whole_prompt_stays_at_hand(self) -> None:
        _, second = self.go_on()
        found = re.search(r"`(\S+[/\\]prompt\.md)`", second)
        assert found
        self.assertIn("## How to work", Path(found[1]).read_text())

    def test_an_agent_that_cannot_resume_reads_everything_again(self) -> None:
        self.read_prompt('echo \'{"session":"s-1"}\'; ', input=TASK)
        with self.without_resume():
            self.assertIn("## How to work", self.read_prompt(session="s-1", input=TASK))

    def without_resume(self) -> Any:
        agent = {name: value for name, value in jobs.AGENT.items() if name != "resume"}
        return mock.patch.object(jobs, "AGENT", agent)


class SecondReviewTest(jobs.JobCase):
    def review(self, tip: str, **given: Any) -> str:
        self.perform(
            "agent",
            'cat >"$(dirname "$ASTRONOUS_OUTPUT")/seen"; exit 3',
            adapter="agent",
            role="code",
            access="read",
            input={"title": "Add b", "done_when": "b exists", **given},
            workspace={"start_commit": tip, "expected_base": self.base},
        )
        newest = max(self.root.glob("work/*/outbox/seen"), key=lambda path: path.stat().st_mtime_ns)
        self.whole = (newest.parents[1] / WHOLE_CHANGE).read_text()
        return newest.read_text()

    def test_a_reviewer_reads_only_what_came_after_the_commit_it_judged(self) -> None:
        first = self.commit("work", {"b.txt": "first\n" * 50}, self.base)
        second = self.commit("work", {"c.txt": "second\n"}, first)
        prompt = self.review(second, reviewed=first, round=2)
        self.assertIn("+second", prompt)
        self.assertNotIn("+first", prompt)
        self.assertIn("+first", self.whole)
        self.assertIn(f"reviewed commit: {first}", prompt)

    def test_a_commit_that_was_not_built_on_the_reviewed_one_is_read_whole(self) -> None:
        first = self.commit("work", {"b.txt": "first\n"}, self.base)
        other = self.commit("other", {"c.txt": "second\n"}, self.base)
        self.assertIn("+second", self.review(other, reviewed=first, round=2))
        self.assertIn("+first", self.review(first, reviewed="e" * 40, round=2))


if __name__ == "__main__":
    unittest.main()

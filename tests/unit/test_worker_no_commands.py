"""An agent that may run no command of the factory reads its skills and messages as plain files."""

import time
from pathlib import Path
from typing import Any

from astronous.adapters import AdapterDefinition, parse_definition
from astronous.worker.context import JobContext
from astronous.worker.mailbox import Mailbox
from astronous.worker.prompt import MESSAGES
from tests.unit import test_worker_jobs as jobs
from tests.unit import test_worker_pack as pack

SKILL = "---\nname: totals\ndescription: How totals are rounded.\n---\nRound once, at the end.\n"
MESSAGE = {"id": 7, "text": "the base moved", "priority": "normal"}


class FilesCase(pack.PackCase):
    allowed: list[str] | None = []

    def setUp(self) -> None:
        super().setUp()
        skill = self.root / "home" / "rulebook" / "skills" / "totals"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(SKILL, encoding="utf-8")
        (skill / "table.txt").write_text("half up\n", encoding="utf-8")

    def agent(self, script: str) -> AdapterDefinition:
        plain = super().agent(script)
        if self.allowed is None:
            return plain
        body = {**jobs.AGENT, "environment": dict(plain.environment), "allowed_commands": self.allowed}
        return parse_definition("agent", body)

    def named(self, prompt: str, start: str) -> Path:
        (line,) = [line for line in prompt.splitlines() if start in line]
        return Path(line.split(start)[1])


class NoCommandTest(FilesCase):
    def test_a_skill_in_the_prompt_is_a_file_the_agent_can_open(self) -> None:
        prompt = self.read_prompt(input=pack.TASK)
        path = self.named(prompt, "How totals are rounded. Read the file ")
        self.assertIn("Round once, at the end.", path.read_text())
        self.assertEqual((path.parent / "table.txt").read_text(), "half up\n")
        self.assertIn("Other files in that folder: table.txt", prompt)
        self.assertNotIn("astronous.knowledge", prompt)

    def test_a_message_becomes_a_file_in_the_folder_the_prompt_names(self) -> None:
        prompt = self.read_prompt(input=pack.TASK)
        (folder,) = self.root.glob("work/*/outbox/messages")
        self.assertIn(str((folder / "plain").resolve()), prompt.splitlines())
        Mailbox(time.time).deliver(MESSAGE, folder)
        self.assertEqual((folder / "plain" / "7.txt").read_text(), "the base moved")

    def test_a_conversation_that_goes_on_reads_where_the_skills_are_now(self) -> None:
        first = self.read_prompt('echo \'{"session":"s-1"}\'; ', input=pack.TASK)
        second = self.read_prompt(session="s-1", input=pack.TASK)
        self.assertNotIn("## How to work", second)
        old, new = (self.named(text, "rounded. Read the file ") for text in (first, second))
        self.assertNotEqual(old, new)
        self.assertTrue(new.is_file())


class AllowedCommandTest(FilesCase):
    allowed = None

    def test_an_agent_without_an_allow_list_keeps_the_commands_and_gets_no_files(self) -> None:
        prompt = self.read_prompt(input=pack.TASK)
        self.assertIn("read totals", prompt)
        self.assertIn("knowledge.messaging", prompt)
        (folder,) = self.root.glob("work/*/outbox")
        self.assertFalse((folder / "skills").exists())
        self.assertFalse((folder / "messages" / "plain").exists())


class EarlyMessageTest(FilesCase):
    def context(self, claimed: dict[str, Any], script: str = "") -> JobContext:
        context = super().context(claimed, script)
        # The loop delivers as soon as the job folder is open, which is before the tree is checked out.
        Mailbox(time.time).deliver(MESSAGE, context.path / MESSAGES)
        return context

    def test_a_message_that_came_before_the_agent_started_is_a_file_too(self) -> None:
        self.read_prompt(input=pack.TASK)
        (folder,) = self.root.glob("work/*/outbox/messages")
        self.assertEqual((folder / "plain" / "7.txt").read_text(), "the base moved")

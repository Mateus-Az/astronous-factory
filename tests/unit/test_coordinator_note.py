"""A person leaves a note for the agents of a request, before or while they work."""

import tempfile
import unittest
from pathlib import Path
from typing import Any

from astronous.coordinator.api import Reply, Role
from astronous.coordinator.nearness import MAX_NOTE, MAX_NOTES
from astronous.quality.roles import load_config
from astronous.worker.model import Job
from astronous.worker.prompt import Material, build_next_prompt, build_prompt
from tests.unit.test_coordinator_flow import observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest

NOTE = "the cause is the rounding"


def prompt_of(job: dict[str, Any], *, goes_on: bool = False) -> str:
    """Return what the worker would tell the agent of a claimed job."""
    spec = job["spec"]
    with tempfile.TemporaryDirectory() as folder:
        built = build_next_prompt if goes_on else build_prompt
        return built(Job.from_dict(job), load_config(), Material(Path(folder))) if spec else ""


class NoteTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.world.request("cart")

    def note(self, text: str = NOTE, by: str = "ana", name: str = "cart") -> Reply:
        body = {"text": text, "by": by}
        return self.world.call(Role.OPERATOR, "POST", f"requests/{name}/note", body)

    def test_a_note_on_a_queued_request_is_in_the_prompt_of_its_first_job(self) -> None:
        self.assertEqual(self.note().status, 200)
        worker = self.world.join()
        observe_base(worker)
        job = only_job(self, self.world, worker)
        self.assertEqual(job["spec"]["input"]["notes"], [f"ana: {NOTE}"])
        for goes_on in (False, True):
            with self.subTest(goes_on=goes_on):
                prompt = prompt_of(job, goes_on=goes_on)
                self.assertIn("## Notes from a person", prompt)
                self.assertIn(f"1. ana: {NOTE}", prompt)

    def test_without_a_note_the_prompt_says_nothing_about_notes(self) -> None:
        worker = self.world.join()
        observe_base(worker)
        job = only_job(self, self.world, worker)
        self.assertNotIn("notes", job["spec"]["input"])
        self.assertNotIn("NOTES", prompt_of(job))

    def test_a_job_that_nobody_took_yet_gets_the_note_in_its_prompt(self) -> None:
        worker = self.world.join()
        observe_base(worker)
        self.world.run()
        self.note()
        job = only_job(self, self.world, worker)
        self.assertEqual(job["spec"]["input"]["notes"], [f"ana: {NOTE}"])
        self.assertEqual(worker.sync()["messages"], [])

    def test_a_running_agent_gets_the_note_as_a_message_and_goes_on(self) -> None:
        worker = self.world.join()
        observe_base(worker)
        job = only_job(self, self.world, worker)
        self.note()
        (message,) = worker.sync()["messages"]
        self.assertEqual(message["key"], job["key"])
        self.assertEqual(message["text"], f"A note from a person, not an agent. ana: {NOTE}")
        self.world.run()
        query = "SELECT status, stop_reason FROM jobs WHERE subject = 'request/cart'"
        self.assertEqual(self.world.rows(query), [{"status": "leased", "stop_reason": ""}])

    def test_status_and_why_show_the_note_and_its_author_and_replay_still_agrees(self) -> None:
        self.world.run()
        self.note()
        self.note()
        (kept,) = self.world.ask("GET", "requests/cart")["notes"]
        self.assertEqual((kept["by"], kept["text"]), ("ana", NOTE))
        (found,) = [
            item for item in self.world.ask("GET", "requests/cart/explain")["items"] if item["rule"] == "note"
        ]
        self.assertEqual((found["reason"], found["facts"]), ("ana left a note", [f"note = {NOTE!r}"]))
        again = self.world.ask("GET", "requests/cart/replay")["items"]
        self.assertTrue(all(item["same"] for item in again), again)

    def test_a_note_that_cannot_be_kept_is_refused(self) -> None:
        for reply, status in (
            (self.note(" "), 400),
            (self.note("x" * (MAX_NOTE + 1)), 400),
            (self.note(by=""), 400),
            (self.note(name="ghost"), 404),
        ):
            self.assertEqual(reply.status, status, reply.body)
        for number in range(MAX_NOTES):
            self.assertEqual(self.note(f"note {number}").status, 200)
        self.assertEqual(self.note("one more").status, 409)
        version = self.world.ask("GET", "requests/cart")["version"]
        self.world.ask("POST", "requests/cart/cancel", {"version": version, "reason": "no"})
        self.world.run()
        self.assertEqual(self.note("late").body["error"]["code"], "ended")


if __name__ == "__main__":
    unittest.main()

"""Files attached to a request reach the job folder of every agent, and one over the limit is refused."""

import hashlib
import io
import json
import unittest
from dataclasses import replace
from typing import Any
from unittest import mock

from astronous.coordinator import intake
from astronous.coordinator.api import Call, Reply, Role
from tests.unit.test_coordinator_slices import AREAS, SLICES, SlicesTest
from tests.unit.test_coordinator_world import World, WorldTest
from tests.unit.test_worker_jobs import JobCase

CONTENT = b"\x89PNG a screenshot"
SHA256 = hashlib.sha256(CONTENT).hexdigest()
FILE = {"name": "shot 1.png", "sha256": SHA256}


def upload(world: World, content: bytes = CONTENT) -> Reply:
    path = f"/v1/attachments/{hashlib.sha256(content).hexdigest()}"
    return world.api.handle(Call("PUT", path, Role.OPERATOR, stream=io.BytesIO(content), size=len(content)))


class CoordinatorTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()

    def send(self, attachments: Any) -> Reply:
        body = {
            "project": "web-shop",
            "title": "t",
            "text": "x",
            "done_when": "y",
            "attachments": attachments,
        }
        return self.world.call(Role.OPERATOR, "POST", "requests", body)

    def test_the_job_of_an_agent_names_the_file_and_any_worker_can_read_it(self) -> None:
        worker = self.world.join()
        self.assertEqual(upload(self.world).status, 200)
        self.world.request("seen", attachments=[FILE])
        self.world.run()
        (job,) = worker.claim()
        self.assertEqual(job["spec"]["input"]["attachments"], [FILE])
        reply = self.world.call(Role.WORKER, "GET", f"attachments/{SHA256}")
        assert reply.file
        self.assertEqual(reply.file.read_bytes(), CONTENT)

    def test_a_request_without_attachments_says_nothing_about_them(self) -> None:
        worker = self.world.join()
        self.world.request("plain")
        self.world.run()
        (job,) = worker.claim()
        self.assertNotIn("attachments", job["spec"]["input"])

    def test_an_upload_over_the_limit_is_refused_with_the_limit(self) -> None:
        with mock.patch.object(intake, "MAX_ATTACHMENT_BYTES", 4):
            reply = upload(self.world)
        self.assertEqual(reply.status, 413)
        self.assertIn("up to 4 bytes", reply.body["error"]["message"])

    def test_a_request_with_a_file_over_the_limit_is_refused_with_the_limit(self) -> None:
        upload(self.world)
        with mock.patch.object(intake, "MAX_ATTACHMENT_BYTES", 4):
            reply = self.send([FILE])
        self.assertEqual(reply.status, 413)
        self.assertIn("up to 4 bytes", reply.body["error"]["message"])

    def test_a_file_that_never_arrived_or_leaves_its_folder_is_refused(self) -> None:
        self.assertEqual(self.send([FILE]).status, 404)
        upload(self.world)
        for attachments in ([{**FILE, "name": "../x"}], [{**FILE, "name": ".."}], [FILE, FILE], "shot"):
            self.assertEqual(self.send(attachments).status, 400, attachments)


class SliceTest(SlicesTest):
    def test_every_slice_of_a_request_keeps_its_files(self) -> None:
        upload(self.world)
        self.world.request("sums", areas=list(AREAS), attachments=[FILE])
        self.worker.finish(self.next_job(), output={"verdict": "split", "summary": "s", "slices": SLICES})
        self.world.run()
        self.answer("accept")
        kept = [row["record"]["plan"].get("attachments") for row in self.requests().values()]
        self.assertEqual(kept, [[FILE]] * 3)


class WorkerTest(JobCase):
    def test_builder_and_reviewer_find_a_read_only_copy_in_their_job_folder(self) -> None:
        fetched: list[str] = []
        self.tools = replace(self.tools, fetch_attachment=lambda sha256: fetched.append(sha256) or CONTENT)
        script = 'cd "$(dirname "$ASTRONOUS_OUTPUT")"; cat >prompt; exit 3'
        for role, access in (("builder", "write"), ("code", "read")):
            self.perform(
                "agent",
                script,
                adapter="agent",
                role=role,
                access=access,
                account="account-a",
                input={"title": "t", "done_when": "y", "attachments": [FILE]},
                workspace={"branch": "astronous/r-1"},
            )
        copies = sorted(self.root.glob("work/*/attachments/shot 1.png"))
        self.assertEqual([path.read_bytes() for path in copies], [CONTENT, CONTENT])
        self.assertEqual([path.stat().st_mode & 0o777 for path in copies], [0o444, 0o444])
        prompts = [path.read_text() for path in sorted(self.root.glob("work/*/outbox/prompt"))]
        for path, text in zip(copies, prompts, strict=True):
            self.assertIn(json.dumps([str(path.resolve())]), text)
        self.assertEqual(fetched, [SHA256, SHA256])

    def test_a_damaged_download_starts_no_agent(self) -> None:
        self.tools = replace(self.tools, fetch_attachment=lambda sha256: b"cut")
        outcome = self.perform(
            "agent",
            "touch started",
            adapter="agent",
            role="builder",
            account="account-a",
            input={"attachments": [FILE]},
            workspace={"branch": "astronous/r-1"},
        )
        self.assertIn("damaged", outcome.output["reason"])
        self.assertFalse(list(self.root.glob("work/*/tree/started")))


if __name__ == "__main__":
    unittest.main()

"""A person parks a request in the backlog so that it never starts, and releases it later."""

from typing import Any

from astronous.coordinator.api import Reply, Role
from tests.unit.test_coordinator_flow import deliver, observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest


class BacklogTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def post(self, action: str, name: str = "cart", **body: Any) -> Reply:
        version = self.world.ask("GET", f"requests/{name}")["version"]
        return self.world.call(
            Role.OPERATOR, "POST", f"requests/{name}/{action}", {"version": version, "by": "ana", **body}
        )

    def hold(self, name: str = "cart") -> Reply:
        return self.post("hold", name, reason="not now")

    def refusal(self, reply: Reply) -> tuple[int, str]:
        return reply.status, str(reply.body["error"]["code"])

    def test_a_held_request_goes_to_the_backlog_and_nothing_starts(self) -> None:
        self.world.request("cart")
        self.assertEqual(self.hold().status, 200)
        self.world.run()
        self.assertEqual(self.world.stage("request/cart"), "backlog")
        self.assertEqual(self.worker.claim(), [])
        self.assertEqual(self.world.rows("SELECT key FROM jobs WHERE subject = ?", "request/cart"), [])

    def test_a_released_request_returns_to_the_queue_and_starts(self) -> None:
        self.world.request("cart")
        self.hold()
        self.world.run()
        self.assertEqual(self.post("release").status, 200)
        job = only_job(self, self.world, self.worker)
        self.assertEqual(job["spec"]["subject"], "request/cart")
        self.assertEqual(self.world.stage("request/cart"), "build")

    def test_a_request_submitted_with_hold_never_starts_a_builder(self) -> None:
        self.world.request("cart", hold=True)
        self.world.run()
        self.assertEqual(self.world.stage("request/cart"), "backlog")
        self.assertEqual(self.worker.claim(), [])
        self.assertEqual(self.world.rows("SELECT key FROM jobs WHERE subject = ?", "request/cart"), [])

    def test_a_held_request_is_cancelled_from_the_backlog(self) -> None:
        self.world.request("cart")
        self.hold()
        self.world.run()
        self.assertEqual(self.world.stage("request/cart"), "backlog")
        self.assertEqual(self.post("cancel", reason="not needed").status, 200)
        self.world.run()
        self.assertEqual(self.world.stage("request/cart"), "cancelled")

    def test_a_request_in_the_backlog_can_be_edited(self) -> None:
        self.world.request("cart")
        self.hold()
        self.world.run()
        self.assertEqual(self.post("edit", risk="high").status, 200)
        self.assertEqual(self.world.ask("GET", "requests/cart")["risk"], "high")

    def test_a_request_whose_work_started_cannot_be_held(self) -> None:
        self.world.request("cart")
        only_job(self, self.world, self.worker)
        self.assertEqual(self.world.stage("request/cart"), "build")
        self.assertEqual(self.refusal(self.hold()), (409, "started"))

    def test_an_ended_request_cannot_be_held_or_released(self) -> None:
        self.world.request("cart")
        self.post("cancel", reason="not needed")
        self.world.run()
        self.assertEqual(self.refusal(self.hold()), (409, "ended"))
        self.assertEqual(self.refusal(self.post("release")), (409, "ended"))

    def test_a_request_that_is_not_held_cannot_be_released(self) -> None:
        self.world.request("cart")
        self.assertEqual(self.refusal(self.post("release")), (409, "not_held"))

    def test_a_release_is_refused_once_it_was_released(self) -> None:
        self.world.request("cart")
        self.hold()
        self.world.run()
        self.post("release")
        self.assertEqual(self.refusal(self.post("release")), (409, "not_held"))

    def test_a_hold_needs_a_reason_and_the_version_that_was_shown(self) -> None:
        self.world.request("cart")
        self.assertEqual(self.refusal(self.post("hold", reason=" ")), (400, "invalid"))
        stale = self.world.call(
            Role.OPERATOR, "POST", "requests/cart/hold", {"version": 0, "by": "ana", "reason": "x"}
        )
        self.assertEqual(self.refusal(stale), (409, "stale"))

    def test_parked_requests_do_not_fill_the_queue_limit(self) -> None:
        limit = self.world.configuration.factory.queued_requests
        for number in range(limit):
            self.world.request(f"held-{number}", hold=True)
        self.world.run()
        self.world.request("cart")
        only_job(self, self.world, self.worker)
        self.assertEqual(self.world.stage("request/cart"), "build")

    def test_work_that_was_delivered_is_not_held_again(self) -> None:
        self.world.request("cart")
        deliver(self, self.world, self.worker, "a" * 40)
        self.assertEqual(self.refusal(self.hold()), (409, "started"))

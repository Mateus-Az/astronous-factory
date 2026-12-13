"""The board: one card per request, with who works on it and for how long."""

from astronous.coordinator.api import Role
from tests.unit.test_coordinator_flow import deliver, observe_base, only_job
from tests.unit.test_coordinator_world import WorldTest, commit


class BoardTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def card(self, name: str) -> dict[str, object]:
        cards = {card["id"]: card for card in self.world.ask("GET", "board")["cards"]}
        return cards[name]

    def test_a_waiting_request_has_nobody(self) -> None:
        self.world.request("cart", priority=5)
        card = self.card("cart")
        self.assertEqual((card["stage"], card["priority"], card["running"]), ("queue", 5, []))
        self.assertEqual((card["last_agent"], card["agent_seconds"]), (None, 0))

    def test_a_card_names_the_agent_and_its_start(self) -> None:
        self.world.request("cart")
        job = only_job(self, self.world, self.worker)
        started = self.world.now
        self.world.now += 90
        card = self.card("cart")
        self.assertEqual(card["stage"], "build")
        self.assertEqual(
            card["running"],
            [
                {
                    "kind": "agent",
                    "job": "builder",
                    "machine": "machine-a",
                    "account": job["spec"]["account"],
                    "model": job["spec"]["model"],
                    "effort": job["spec"]["effort"],
                    "started_at": started,
                    "ended_at": None,
                }
            ],
        )
        self.assertEqual(card["agent_seconds"], 90)

    def test_time_of_an_agent_stops_when_it_ends(self) -> None:
        self.world.request("cart")
        job = only_job(self, self.world, self.worker)
        self.world.now += 60
        self.worker.finish(job, commit=commit(1), output={"status": "delivered"})
        self.world.now += 600
        card = self.card("cart")
        self.assertEqual((card["running"], card["agent_seconds"]), ([], 60))

    def test_checks_of_a_batch_show_on_its_requests(self) -> None:
        self.world.request("cart")
        deliver(self, self.world, self.worker, commit(1))
        only_job(self, self.world, self.worker)
        card = self.card("cart")
        self.assertTrue(card["batch"])
        self.assertEqual([item["kind"] for item in card["running"]], ["check"])  # type: ignore[attr-defined]

    def test_a_number_names_a_request_for_good(self) -> None:
        self.world.request("cart")
        deliver(self, self.world, self.worker, commit(1))
        self.world.request("cart")
        self.world.request("menu")
        self.assertEqual((self.card("cart")["number"], self.card("menu")["number"]), (1, 2))

    def test_a_request_names_what_it_waits_for(self) -> None:
        self.world.request("cart")
        self.world.request("menu", depends_on=["cart"])
        self.assertEqual(self.world.ask("GET", "requests/menu")["depends_on"], ["cart"])

    def test_every_stage_of_the_flow_is_there_with_its_total(self) -> None:
        for name in ("one", "two"):
            self.world.request(name)
        project = self.world.ask("GET", "board")["projects"][0]
        totals = {stage["id"]: stage["total"] for stage in project["stages"]}
        self.assertEqual((totals["queue"], totals["build"], totals["main"]), (2, 0, 0))

    def test_what_ended_long_ago_leaves_the_board(self) -> None:
        self.world.request("cart")
        version = self.world.ask("GET", "requests/cart")["version"]
        self.world.ask("POST", "requests/cart/cancel", {"version": version, "reason": "not needed"})
        self.world.run()
        self.assertEqual(self.card("cart")["stage"], "cancelled")
        self.world.now += 8 * 86_400
        self.assertEqual(self.world.ask("GET", "board")["cards"], [])

    def test_the_machine_of_an_agent_may_not_read_the_board(self) -> None:
        self.assertEqual(self.world.call(Role.WORKER, "GET", "board").status, 404)

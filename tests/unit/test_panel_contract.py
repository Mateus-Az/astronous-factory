"""The panel over the real coordinator, so that the fake factory of the other tests cannot drift from it."""

from astronous.coordinator.service import Coordinator
from astronous.interface.panel import Panel
from astronous.interface.panel.coordinator import HttpCoordinator
from tests.unit.test_coordinator_world import WorldTest, make_configuration
from tests.unit.test_panel_world import Browser, PanelTest, make_settings

REQUEST = {
    "project": "web-shop",
    "title": "cart",
    "text": "do it",
    "done_when": "it works",
    "request_id": "cart",
}


class ContractTest(WorldTest):
    def test_a_new_request_and_its_decisions_reach_the_page(self) -> None:
        coordinator = Coordinator(make_configuration(self.folder), self.folder / "home")
        coordinator.__enter__()
        self.addCleanup(coordinator.__exit__, None, None, None)
        client = HttpCoordinator("127.0.0.1", coordinator.port, "secret-of-the-operator")
        panel = Panel(make_settings(), client, self.folder / "home")
        panel.__enter__()
        self.addCleanup(panel.__exit__, None, None, None)
        browser = Browser(panel.port)
        self.assertEqual(browser.enter(panel.issue_link()), 200)
        client.post("requests", body=REQUEST)
        PanelTest.wait_until(self, lambda: browser.read("/api/requests")["total"] == 1)  # type: ignore[arg-type]
        PanelTest.wait_until(self, lambda: browser.read("/api/request?id=cart")["decisions"])  # type: ignore[arg-type]
        self.assertEqual(
            {item["id"] for item in browser.read("/api/capacity")["machines"]}, {"machine-a", "machine-b"}
        )
        self.assertEqual(browser.post("/api/answer", {"question": "missing/q", "answer": "approve"})[0], 404)
        self.assertEqual(browser.call("GET", f"/api/evidence?sha256={'0' * 64}")[0], 404)
        self.assertEqual(browser.read("/api/live")["problem"], "")

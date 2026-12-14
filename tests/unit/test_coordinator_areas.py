"""Requests without areas run one at a time: a person is told why, and a project may require areas."""

import unittest
from dataclasses import replace

from astronous.coordinator.api import Reply, Role
from tests.unit.test_coordinator_flow import observe_base
from tests.unit.test_coordinator_world import World, WorldTest, make_configuration


class SharedAreaTest(WorldTest):
    def test_the_second_request_without_areas_says_who_is_ahead(self) -> None:
        world = self.make_world()
        observe_base(world.join())
        world.request("cart", areas=[])
        world.run()
        world.request("menu", areas=[])
        world.run()
        world.reach_disk()
        expected = "waits for another request without areas: cart holds the shared area `undeclared`"
        self.assertEqual(world.ask("GET", "requests/menu")["reason"], expected)
        self.assertEqual(world.ask("GET", "requests/menu/explain")["held"], expected)
        self.assertNotEqual(world.ask("GET", "requests/cart")["reason"], expected)


class RequiredAreasTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        configuration = make_configuration(self.folder)
        shop = replace(configuration.projects["web-shop"], areas="required")
        self.world = World(self.folder, replace(configuration, projects={"web-shop": shop}))
        self.addCleanup(lambda: self.world.stop())

    def submit(self, areas: list[str]) -> Reply:
        body = {"project": "web-shop", "title": "cart", "text": "add", "done_when": "it adds"}
        return self.world.call(Role.OPERATOR, "POST", "requests", {**body, "areas": areas})

    def test_a_person_must_name_areas(self) -> None:
        refused = self.submit([])
        self.assertEqual(refused.status, 400)
        self.assertIn("--area", refused.body["error"]["message"])
        self.assertEqual(self.submit(["cart"]).status, 201)

    def test_an_edit_cannot_remove_the_last_area(self) -> None:
        self.world.request("cart")
        version = self.world.ask("GET", "requests/cart")["version"]
        body = {"version": version, "by": "ana", "areas": []}
        self.assertEqual(self.world.call(Role.OPERATOR, "POST", "requests/cart/edit", body).status, 400)


if __name__ == "__main__":
    unittest.main()

"""The reports of the web page, from what `usage` really writes and from real reviews."""

import contextlib
import io
import json
import unittest
from typing import Any
from unittest import mock

from astronous.coordinator.api import Role
from astronous.routing.usage.cli import main as usage
from tests.unit.test_coordinator_flow import APPROVED, observe_base, only_job
from tests.unit.test_coordinator_world import World, WorldTest, commit

NOW = 1_800_000_000


class ReportTest(WorldTest):
    def setUp(self) -> None:
        super().setUp()
        self.world: World = self.make_world()
        self.worker = self.world.join()
        observe_base(self.worker)

    def usage(self, *command: str, **records: Any) -> None:
        home = {"ASTRONOUS_HOME": str(self.world.runtime.home)}
        given = self.folder / "records.json"
        given.write_text(json.dumps(records))
        config = self.folder / "usage.yaml"
        config.write_text("sources: []\n")
        options = ["--config", str(config), "--now", str(NOW), *command]
        with mock.patch.dict("os.environ", home), contextlib.redirect_stdout(io.StringIO()) as printed:
            code = usage([*options, "--input", str(given)] if records else options)
        self.assertEqual(code, 0, printed.getvalue())

    def test_report_nobody_measured_is_missing_and_not_zero(self) -> None:
        for name in ("quota", "cost", "weather"):
            self.assertEqual(self.world.call(Role.OPERATOR, "GET", f"reports/{name}").status, 404)

    def test_quota_and_cost_come_from_usage(self) -> None:
        reading = {
            "provider": "provider-a",
            "account": "account-a",
            "window": "week",
            "source": "test",
            "resets_at": NOW + 36000,
        }
        readings = [
            {**reading, "read_at": NOW - 3600, "used_pct": 40.0},
            {**reading, "read_at": NOW, "used_pct": 50.0},
        ]
        self.usage("record", readings=readings)
        self.usage("forecast")
        self.usage("summary")
        (account,) = self.world.ask("GET", "reports/quota")["accounts"]
        self.assertEqual((account["account"], account["window"]), ("account-a", "week"))
        self.assertEqual(account["resets_at"], NOW + 36000)
        self.assertGreater(account["ceiling_at"], NOW)
        cost = self.world.ask("GET", "reports/cost")
        self.assertEqual((cost["total"], cost["accounts"]), (None, []))

    def test_reviewers_are_counted_and_unchecked_findings_are_not_confirmed(self) -> None:
        self.world.request("cart")
        build = only_job(self, self.world, self.worker)
        self.worker.finish(build, commit=commit(1), output={"status": "delivered"})
        self.worker.finish(only_job(self, self.world, self.worker))
        self.worker.finish(only_job(self, self.world, self.worker), output=APPROVED)
        (reviewer,) = self.world.ask("GET", "reports/quality")["reviewers"]
        self.assertEqual((reviewer["verdicts"], reviewer["findings"], reviewer["confirmed"]), (1, 0, None))
        items = [{"status": "confirmed"}, {"status": "rejected"}]
        settled = json.dumps({"output": {"findings": [{}], "settled": {"items": items}}})
        self.world.runtime.store.change(
            lambda change: change.connection.execute(
                "UPDATE jobs SET result = ? WHERE slot LIKE 'start_agent:reviewer%'", (settled,)
            )
        )
        (reviewer,) = self.world.ask("GET", "reports/quality")["reviewers"]
        self.assertEqual((reviewer["findings"], reviewer["confirmed"]), (2, 1))


if __name__ == "__main__":
    unittest.main()

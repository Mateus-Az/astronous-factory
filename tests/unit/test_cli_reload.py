"""Comparison of two configurations before a reload."""

from astronous.config import Busy, difference
from tests.unit.test_cli_config import THREE_PROJECTS, ConfigurationTest


class DifferenceTest(ConfigurationTest):
    def test_same_file_changes_nothing(self) -> None:
        change = difference(self.load(), self.load(), Busy())
        self.assertEqual((change.changes, change.refusals, change.restart), ((), (), ()))

    def test_lower_limit_is_a_change_and_never_a_refusal(self) -> None:
        new = self.load(THREE_PROJECTS.replace("limits: {agents: 4}", "limits: {agents: 1}"))
        busy = Busy(projects=frozenset({"date-library"}))
        change = difference(self.load(), new, busy)
        # The second one follows the first while the project does not write its own.
        expected = ("projects.date-library.agents: 4 -> 1", "projects.date-library.open_requests: 4 -> 1")
        self.assertEqual(change.changes, expected)
        self.assertEqual(change.refusals, ())

    def test_only_an_account_without_open_work_may_disappear(self) -> None:
        line = next(line for line in THREE_PROJECTS.splitlines(True) if "account-b:" in line)
        active, new = self.load(), self.load(THREE_PROJECTS.replace(line, ""))
        self.assertEqual(difference(active, new, Busy()).refusals, ())
        refusals = difference(active, new, Busy(accounts=frozenset({"account-b"}))).refusals
        self.assertEqual(
            refusals, ("accounts.account-b: has open work and cannot be removed; drain it first",)
        )

    def test_changed_flow_waits_for_a_person(self) -> None:
        new = self.load(THREE_PROJECTS.replace("{reworks: 1}", "{reworks: 3}"))
        changes = difference(self.load(), new, Busy()).changes
        self.assertEqual(changes, ("flows.careful: changed; inactive until `astronous activate careful`",))

    def test_address_needs_a_restart(self) -> None:
        new = self.load(THREE_PROJECTS.replace(":7410", ":7411"))
        self.assertEqual(difference(self.load(), new, Busy()).restart, ("factory.port",))

"""`astronous simulate`: the real engine and the real configuration over a pretend world."""

import json
import subprocess
from unittest import mock

from tests.unit.test_cli_home import CommandTest, example, make_home


class SimulateTest(CommandTest):
    def simulate(self, *arguments: str) -> dict[str, list[dict[str, str]]]:
        code, text, errors = self.run_command("simulate", *arguments, "--json")
        self.assertEqual((code, errors), (0, ""))
        return json.loads(text)

    def path_of(self, answer: dict[str, list[dict[str, str]]], subject: str) -> list[str]:
        return [item["to"] for item in answer["decisions"] if item["subject"] == subject and item["to"]]

    def test_each_example_takes_its_requests_to_main(self) -> None:
        for name, project in (("web-site", "web-shop"), ("library", "date-library"), ("game", "puzzle-game")):
            with self.subTest(name):
                make_home(self.home, example(name))
                answer = self.simulate(project, "--requests", "4")
                self.assertEqual(answer["ended"], {f"request/r-{number}": "main" for number in range(1, 5)})
                self.assertEqual(
                    self.path_of(answer, "request/r-1"), ["build", "gate", "review", "batch", "main"]
                )
                expected = ["tests", "evidence", "approval", "merge", "main"]
                self.assertEqual(self.path_of(answer, "batch/b-1"), expected)

    def test_next_request_starts_only_when_an_open_one_reached_main(self) -> None:
        text = example("library").replace(
            "    limits: {agents: 4} # also", "    limits: {agents: 4, open_requests: 1} # also"
        )
        make_home(self.home, text)
        answer = self.simulate("date-library", "--requests", "2")
        steps = [
            (item["subject"], item["to"]) for item in answer["decisions"] if item["to"] in ("build", "main")
        ]
        requests = [step for step in steps if step[0].startswith("request/")]
        self.assertEqual(
            requests,
            [
                ("request/r-1", "build"),
                ("request/r-1", "main"),
                ("request/r-2", "build"),
                ("request/r-2", "main"),
            ],
        )

    def test_step_after_the_merge_shows_in_the_path_of_the_batch(self) -> None:
        text = example("library").replace("gates: {gate: check,", "gates: {gate: check, after: check,")
        make_home(self.home, text)
        answer = self.simulate("date-library", "--requests", "1")
        self.assertEqual(self.path_of(answer, "batch/b-1")[-3:], ["merge", "after", "main"])

    def test_bad_result_goes_to_rework_and_comes_back(self) -> None:
        make_home(self.home, example("web-site"))
        for job in ("gate", "reviewer"):
            with self.subTest(job):
                path = self.path_of(
                    self.simulate("web-shop", "--requests", "1", "--fail", job), "request/r-1"
                )
                self.assertEqual(path[path.index("rework") :][:3], ["rework", "queue", "build"])
                self.assertEqual(path[-1], "main")

    def test_failed_batch_sends_back_only_the_culprit(self) -> None:
        make_home(self.home, example("library"))
        answer = self.simulate("date-library", "--requests", "2", "--fail", "tests")
        self.assertEqual(self.path_of(answer, "batch/b-1"), ["tests", "isolate", "closed"])
        builds = [item["subject"] for item in answer["decisions"] if item["job"] == "builder"]
        self.assertEqual(sorted(builds), ["request/r-1", "request/r-1", "request/r-2"])
        self.assertEqual(set(answer["ended"].values()), {"main"})

    def test_culprit_of_a_batch_enters_another_one_and_reaches_main(self) -> None:
        make_home(self.home, example("library"))
        answer = self.simulate("date-library", "--requests", "1", "--fail", "tests")
        self.assertEqual(answer["ended"], {"request/r-1": "main"})

    def test_tasks_opened_together_spread_over_the_accounts(self) -> None:
        make_home(self.home, example("library"))
        decisions = self.simulate("date-library", "--requests", "4")["decisions"]
        builders = [item["place"].split("/")[1] for item in decisions if item["job"] == "builder"]
        self.assertEqual(sorted(builders), ["account-a", "account-a", "account-b", "account-b"])

    def test_disabled_accounts_stop_the_simulation_with_the_reason(self) -> None:
        make_home(self.home, example("web-site").replace("enabled: true, ", ""))
        answer = self.simulate("web-shop", "--requests", "1")
        self.assertEqual((answer["ended"], answer["decisions"]), ({}, []))
        self.assertIn("a person has not enabled it", answer["waiting"]["request/r-1"])

    def test_tests_run_on_the_reference_machine_and_gpu_work_where_the_gpu_is(self) -> None:
        make_home(self.home, example("game"))
        decisions = self.simulate("puzzle-game", "--requests", "6")["decisions"]
        places = {
            job: {item["place"] for item in decisions if item["job"] == job} for job in ("tests", "evidence")
        }
        self.assertEqual(places, {"tests": {"machine-a"}, "evidence": {"machine-b"}})

    def test_same_configuration_gives_the_same_decisions_and_starts_nothing(self) -> None:
        make_home(self.home, example("game"))
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("a process was started")):
            first, second = (self.simulate("puzzle-game") for _ in range(2))
        self.assertEqual(first, second)

    def test_unknown_project_is_refused_with_a_suggestion(self) -> None:
        make_home(self.home, example("web-site"))
        code, _, errors = self.run_command("simulate", "web-shpo")
        self.assertEqual(code, 1)
        self.assertIn('unknown project "web-shpo"; did you mean "web-shop"?', errors)

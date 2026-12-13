"""A flow that contradicts itself does not enter, and a new one needs a person."""

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from astronous.common.errors import ConfigError
from astronous.engine.activation import FlowFile, activate, active_flow
from astronous.engine.database import create_tables
from astronous.engine.flow import DEFAULT_FLOW
from astronous.engine.flow_checks import check_flow, check_moves, load_flow
from astronous.engine.flow_parser import parse_flow
from astronous.engine.state.settings import parse_settings
from tests.unit.engine_world import FLOW, NOW, SETTINGS

SOURCE = DEFAULT_FLOW.read_text(encoding="utf-8")
MERGE_RULE = "when: [[approval.answer, ==, approve], [base.current, ==, true]], do: merge, job: base"

# What to replace in the packaged flow, with what, and what the refusal must say.
DEFECTS = {
    "unknown stage": ("to: rework}", "to: nowhere}", "request.gate.R13: 'nowhere' is not a stage"),
    "unknown fact": ("[gate.result, ==, failed]", "[gate.color, ==, failed]", "gate.color is not declared"),
    "unknown action": ("do: run, job: gate", "do: guess, job: gate", "'guess' is not one of"),
    "engine action": ("do: run, job: gate", "do: close_work, job: gate", "cannot order close_work"),
    "unknown people": ("job: answer_request}", "job: anybody}", "nobody is listed in people.anybody"),
    "impossible literal": (
        "[gate.result, ==, failed]",
        "[gate.result, ==, broken]",
        "'broken' is not a possible",
    ),
    "unbound verdict": ("collector: verdicts, bound: commit}", "collector: verdicts}", "facts.review"),
    "missing deadline": ("      deadline: 150m\n", "", "request.gate: needs deadline"),
    "missing attempts": ("deadline: 150m\n      attempts: 3\n", "deadline: 150m\n", "needs attempts"),
    "merge without approval": (
        MERGE_RULE,
        "when: [[base.current, ==, true]], do: merge, job: base",
        "B19: merge needs",
    ),
    "repeated id": ("{id: R14,", "{id: R13,", "R13 is used twice"),
    "unreachable stage": ("to: isolate}", "to: closed}", "nothing leads to isolate"),
    "unknown key": ("job: gate}", "job: gate, colour: red}", "unknown key colour"),
    "watch without episode": (
        "collector: usage, bound: episode",
        "collector: usage",
        "W6: read a fact bound",
    ),
    "bad duration": ("deadline: 150m", "deadline: soon", "deadline must be a duration"),
    "bad operator": (
        "[gate.result, absent]], do: run",
        "[gate.result, missing]], do: run",
        "'missing' is not one of",
    ),
    "order on text": (
        "[gate.result, ==, failed]",
        '[gate.result, "<", failed]',
        "gate.result is not a number",
    ),
    "repeated key": ("  reworks: 2", "  reworks: 9\n  reworks: 2", "reworks is repeated"),
    "limit of zero": ("recheck: 30m", "recheck: 0s", "limits.recheck: must be more than 0"),
    "move to itself": (
        "[gate.result, ==, failed]], to: rework}",
        "[gate.result, ==, failed]], to: gate}",
        "request.gate (R13): it moves to itself",
    ),
    "circle without a person": (
        "- {id: R22, when: [[answer.choice, ==, retry]], to: queue}",
        "- {id: R22, to: rework}",
        "escalated.R22: only a person's answer",
    ),
    "unanswered question goes on": (
        "deadline: 3h\n      on_exhausted: alert\n      rules:\n        - {id: R22",
        "deadline: 3h\n      on_exhausted: queue\n      rules:\n        - {id: R22",
        "request.escalated: on_exhausted may only be",
    ),
    "message per item": (
        "do: notify, job: collision",
        "do: notify, each: collision.open, job: collision",
        "`each`",
    ),
    "delayed rule": ("{id: R13, when", "{id: R13, after: 5m, when", "R13 acts at once"),
    "missing limit": ("  recheck: 30m\n", "", "recheck"),
}


class CheckTest(unittest.TestCase):
    def test_packaged_flow_is_valid(self) -> None:
        check_flow(FLOW)

    def test_each_defect_is_refused_by_name(self) -> None:
        for defect, (old, new, message) in DEFECTS.items():
            with self.subTest(defect):
                self.assertIn(old, SOURCE)
                with self.assertRaisesRegex(ConfigError, re.escape(message)):
                    check_flow(parse_flow(SOURCE.replace(old, new)))

    def test_stage_that_leads_to_no_end_is_refused(self) -> None:
        source = SOURCE
        for old, new in (
            ("{id: B1, except: [merge]", "{id: B1, except: [merge, escalated]"),
            ("{id: B2, except: [batch,", "{id: B2, except: [escalated, batch,"),
            ("{id: B20, when: [[answer.choice, ==, retry]], to: batch}", "{id: B20, do: notify, job: again}"),
            (
                "{id: B21, when: [[answer.choice, ==, cancel]], to: closed}",
                "{id: B21, do: notify, job: stop}",
            ),
        ):
            self.assertIn(old, source)
            source = source.replace(old, new)
        with self.assertRaisesRegex(ConfigError, "batch: no ended stage can be reached from escalated"):
            check_flow(parse_flow(source))

    def test_approval_from_anywhere_but_a_person_is_refused(self) -> None:
        source = SOURCE.replace(
            "approval.answer: {type: text, values: [approve, reject], collector: answers",
            "approval.answer: {type: text, values: [approve, reject], collector: job",
        )
        with self.assertRaisesRegex(ConfigError, "merge needs"):
            check_flow(parse_flow(source))

    def test_moves_fit_the_request_state(self) -> None:
        check_moves(FLOW, SETTINGS)

    def test_move_the_state_refuses_is_named_with_the_fix(self) -> None:
        stages = {name: {"next": list(stage.next)} for name, stage in SETTINGS.stages.items()}
        stages["gate"]["next"].remove("cancelled")
        with self.assertRaisesRegex(ConfigError, r"request.gate \(R1\): add cancelled to stages.gate.next"):
            check_moves(FLOW, parse_settings({"stages": stages}))

    def test_missing_file_says_what_to_do(self) -> None:
        with self.assertRaisesRegex(ConfigError, "does not exist; copy"):
            load_flow(Path("/nonexistent/flow.yaml"))


class ActivationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        create_tables(self.connection)
        activate(self.connection, FLOW, [("request", "gate")], NOW)

    def test_active_flow_survives_a_new_one_that_is_refused(self) -> None:
        smaller = parse_flow(
            SOURCE.replace("review:", "inspection:").replace("to: review}", "to: inspection}")
        )
        with self.assertRaisesRegex(ConfigError, "no request.review"):
            activate(self.connection, smaller, [("request", "review")], NOW)
        self.assertEqual(active_flow(self.connection), FLOW)

    def test_changed_file_is_a_problem_until_activated(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "flow.yaml"
            for content, problem in (
                (SOURCE, ""),
                (SOURCE + "\n# edited\n", "changed; activate"),
                ("[", "YAML"),
            ):
                path.write_text(content, encoding="utf-8")
                fact = FlowFile(path, FLOW).collect(["flow/main/flow.problem"], NOW)["flow/main/flow.problem"]
                self.assertIn(problem, str(fact.value))
                self.assertEqual(bool(problem), bool(fact.value))


if __name__ == "__main__":
    unittest.main()

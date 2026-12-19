"""Behavior of the evaluation parts that decide: cases, checks, agents' answers, statistics and verdicts."""

import json
import os
import random
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import AdapterError, ConfigError
from astronous.quality.evaluation import process
from astronous.quality.evaluation.agents import CommandAgent, ScriptedAgent, read_answer
from astronous.quality.evaluation.cases import BUILT_IN, load_case, load_cases
from astronous.quality.evaluation.comparison import Rules, Verdict, compare, pair_runs
from astronous.quality.evaluation.judge import Judgement, Label, Question, measure, read_labels
from astronous.quality.evaluation.model import AgentAnswer, CheckResult, Ending, RunResult, Task
from astronous.quality.evaluation.proof import prove
from astronous.quality.evaluation.statistics import (
    CaseCount,
    difference,
    error_rate_for_look,
    exact_p_value,
    mean_difference,
    repetitions_needed,
)
from astronous.quality.evaluation.trees import Tree, changed_paths, fingerprints, matches_any
from astronous.quality.evaluation.trial import Bench, run_trial
from astronous.quality.programs import visible_variables
from tests.unit.programs_world import EXISTS, FAILS, NOTHING, ends_soon, python

RULES = Rules(error_rate=0.05, smallest_difference=0.1)
CASE = {
    "summary": "Adds a file.",
    "request": "Add b.txt.",
    "files": {"a.txt": "a\n"},
    "checks": [
        {"name": "exists", "command": EXISTS},
        {"name": "scope", "changed_within": ["b.txt"]},
    ],
}
SOLUTIONS = {
    "good": {"adds": {"decision": "done", "files": {"b.txt": "b\n"}}},
    "bad": {
        "nothing": {"decision": "done"},
        "breaks": {"decision": "done", "files": {"a.txt": "x\n", "b.txt": "b\n"}},
    },
}


def stored(case: str, repetition: int, passed: bool, side: str = "x", **changes: Any) -> RunResult:
    return replace(
        RunResult(
            run_id=f"{side}/{case}/{repetition}",
            case=case,
            repetition=repetition,
            ending=Ending.FINISHED,
            decision="done",
            answer="",
            checks=(CheckResult("check", passed),),
            changed=(),
            changes="",
            cost=0.1,
            cost_reported=True,
            duration_s=2.0,
        ),
        **changes,
    )


def write_case(root: Path, name: str = "adds-a-file", solutions: Any = SOLUTIONS, **changes: Any) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "case.yaml").write_text(yaml.safe_dump({**CASE, **changes}))
    if solutions:
        (folder / "solutions.yaml").write_text(yaml.safe_dump(solutions))
    return folder


class FolderTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bench = Bench(
            self.root / "work", "Answer in JSON.", (".git", "__pycache__"), 0.5, time.monotonic
        )


class BuiltInCasesTest(FolderTest):
    def test_every_built_in_case_tells_good_from_bad(self) -> None:
        cases = load_cases(["built-in"], self.root)
        self.assertEqual(len(cases), 6)
        for case in cases:
            with self.subTest(case=case.name):
                self.assertEqual(prove(case, self.bench).problems, ())

    def test_every_built_in_case_is_small(self) -> None:
        for path in BUILT_IN.glob("*/*.yaml"):
            self.assertLess(path.stat().st_size, 5000, path)


class CaseFileTest(FolderTest):
    def refuse(self, pattern: str, **changes: Any) -> None:
        with self.assertRaisesRegex(ConfigError, pattern):
            load_case(write_case(self.root / str(len(list(self.root.iterdir()))), **changes))

    def test_broken_cases_are_refused_with_the_place(self) -> None:
        check = {"name": "x", "command": NOTHING}
        self.refuse("unknown key 'typo'", typo=1)
        self.refuse("request: must be a text", request=" ")
        self.refuse("checks: must be a list", checks=[])
        self.refuse("exactly one of", checks=[{"name": "x"}])
        self.refuse("exactly one of", checks=[{**check, "judge": "good?"}])
        self.refuse("same name", checks=[check, check])
        self.refuse("decided by code", checks=[{"name": "x", "judge": "good?"}])
        self.refuse("unknown decision 'maybe'", checks=[{"name": "x", "decision": ["maybe"]}])
        self.refuse("regular expression", checks=[{"name": "x", "answer_matches": "("}])
        self.refuse("timeout", checks=[{**check, "timeout": 5}])
        self.refuse("inside the project", files={"../out.txt": ""})
        self.refuse("inside the project", files={"/out.txt": ""})
        self.refuse("command: must be a list", setup=["npm ci"])

    def test_yaml_that_is_not_yaml_or_not_there_is_refused(self) -> None:
        folder = self.root / "broken"
        folder.mkdir()
        with self.assertRaisesRegex(ConfigError, "does not exist"):
            load_case(folder)
        (folder / "case.yaml").write_text("a: [")
        with self.assertRaisesRegex(ConfigError, "not valid YAML"):
            load_case(folder)

    def test_two_cases_with_one_name_are_refused(self) -> None:
        first, second = write_case(self.root / "1"), write_case(self.root / "2")
        with self.assertRaisesRegex(ConfigError, "two cases are named"):
            load_cases([str(first), str(second)], self.root)

    def test_fingerprint_follows_what_changes_a_result_and_nothing_else(self) -> None:
        original = load_case(write_case(self.root / "1")).fingerprint
        same = load_case(write_case(self.root / "2", summary="Other words.", solutions=None)).fingerprint
        self.assertEqual(original, same)
        for number, change in enumerate(
            (
                {"request": "Add b."},
                {"files": {"a.txt": "b\n"}},
                {"check_files": {"c.txt": ""}},
                {"setup": [NOTHING]},
                {"checks": CASE["checks"][:1]},
            )
        ):
            changed = load_case(write_case(self.root / f"c{number}", **change)).fingerprint
            self.assertNotEqual(original, changed, change)

    def test_files_of_the_project_folder_count_in_the_fingerprint(self) -> None:
        folder = write_case(self.root / "1")
        (folder / "project").mkdir()
        (folder / "project" / "big.bin").write_bytes(b"\0\1")
        first = load_case(folder).fingerprint
        (folder / "project" / "big.bin").write_bytes(b"\0\2")
        self.assertNotEqual(first, load_case(folder).fingerprint)


class ProofTest(FolderTest):
    def problems(self, solutions: Any, **changes: Any) -> str:
        folder = write_case(self.root / str(len(list(self.root.iterdir()))), solutions=solutions, **changes)
        return "\n".join(prove(load_case(folder), self.bench).problems)

    def test_a_case_that_proves_nothing_is_reported(self) -> None:
        good, bad = SOLUTIONS["good"], SOLUTIONS["bad"]
        self.assertEqual(self.problems(SOLUTIONS), "")
        self.assertIn("has no bad solution", self.problems({"good": good}))
        self.assertIn("has no good solution", self.problems({"bad": bad}))
        self.assertIn("'adds' passes every check", self.problems({"good": good, "bad": good}))
        self.assertIn("'nothing' fails: exists", self.problems({"good": bad, "bad": bad}))

    def test_a_check_that_never_refuses_is_reported(self) -> None:
        only_one = {"good": SOLUTIONS["good"], "bad": {"nothing": {"decision": "done"}}}
        self.assertIn("no bad solution fails the check 'scope'", self.problems(only_one))


class TrialTest(FolderTest):
    def trial(self, code: str, timeout_s: float = 20, **changes: Any) -> RunResult:
        case = load_case(write_case(self.root / str(len(list(self.root.iterdir()))), **changes))
        agent = CommandAgent(tuple(python(code)), pass_environment=("PATH",), timeout_s=timeout_s)
        return run_trial(self.bench, agent, case, 1, "run")

    def test_agent_gets_request_and_instructions_in_a_clean_repository(self) -> None:
        result = self.trial(
            "import subprocess, sys; open('b.txt', 'w').write(sys.stdin.read())\n"
            "print(subprocess.run(['git', 'status', '--porcelain'], capture_output=True, text=True).stdout)\n"
            """print('{"decision": "done", "text": "ok", "cost": 0.2}')"""
        )
        self.assertTrue(result.passed(count_judge=False), result)
        self.assertIn("+Add b.txt.", result.changes)
        self.assertIn("+Answer in JSON.", result.changes)
        self.assertEqual((result.changed, result.decision, result.cost), (("b.txt",), "done", 0.2))
        self.assertEqual(list(self.bench.work_folder.iterdir()), [])

    def test_check_files_are_hidden_from_the_agent_and_replace_what_it_wrote(self) -> None:
        result = self.trial(
            "import os; os.mkdir('checks'); open('checks/c.py', 'w').close(); open('b.txt', 'w').close()",
            check_files={"checks/c.py": "raise SystemExit(1)"},
            checks=[{"name": "hidden", "command": [sys.executable, "checks/c.py"]}],
        )
        self.assertEqual((result.ending, result.checks[0].passed), ("finished", False))

    def test_a_link_left_by_the_agent_cannot_move_check_files_outside(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        self.trial(
            f"import os; os.symlink({str(outside)!r}, 'checks', True)", check_files={"checks/c.sh": "exit 1"}
        )
        self.assertEqual(list(outside.iterdir()), [])

    def test_committed_work_still_counts_as_changed(self) -> None:
        result = self.trial(
            "import os; open('a.txt', 'w').write('x')\n"
            "raise SystemExit(os.system('git add -A && git -c user.name=a -c user.email=a commit -qm x'))"
        )
        self.assertEqual(result.changed, ("a.txt",))

    def test_timeout_and_crash_fail_the_run_and_unknown_cost_is_charged(self) -> None:
        started = time.monotonic()
        late = self.trial(
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); time.sleep(30)",
            timeout_s=0.2,
        )
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((late.ending, late.cost, late.cost_reported), ("timed_out", 0.5, False))
        crashed = self.trial(
            "import sys; open('b.txt', 'w').close(); print('broken', file=sys.stderr); sys.exit(3)"
        )
        self.assertEqual((crashed.ending, crashed.passed(count_judge=False)), ("crashed", False))
        self.assertIn("exit 3: broken", crashed.detail)

    def test_broken_setup_is_the_fault_of_the_case(self) -> None:
        with self.assertRaisesRegex(ConfigError, "setup .* failed"):
            self.trial("", setup=[FAILS])
        self.assertEqual(list(self.bench.work_folder.iterdir()), [])

    def test_a_judge_without_an_answer_does_not_count_the_run(self) -> None:
        class Silent:
            identity = "silent"

            def judge(self, question: Question, stop: threading.Event) -> Judgement:
                raise AdapterError("no answer")

        self.bench = replace(self.bench, judge=Silent())
        checks = [*CASE["checks"], {"name": "clear", "judge": "Is it clear?"}]
        self.assertEqual(self.trial("open('b.txt', 'w').close()", checks=checks).ending, "unavailable")


class ProcessTest(FolderTest):
    def program(self, *argv: str, **changes: Any) -> process.Finished:
        return process.run(process.Program(argv, self.root, visible_variables((), os.environ), 20, **changes))

    def test_endless_output_is_stopped(self) -> None:
        endless = "import os\nwhile True:\n    os.write(1, b'y' * 65536)"
        self.assertIn("wrote more than", self.program(*python(endless)).limit)

    def test_a_program_past_a_limit_is_ended_with_its_children(self) -> None:
        family = "import subprocess, sys; child = subprocess.Popen([sys.executable, '-c', sys.argv[1]])\n"
        told = "open('child', 'w').write(str(child.pid))\n"
        endings = {
            "took longer": "import time; time.sleep(60)",
            "wrote more than": "import os\nwhile True:\n    os.write(1, b'y' * 65536)",
        }
        for limit, ending in endings.items():
            with self.subTest(limit):
                command = (*python(family + told + ending), "import time; time.sleep(60)")
                timeout_s = 2 if limit == "took longer" else 60
                ended = process.run(
                    process.Program(command, self.root, visible_variables((), os.environ), timeout_s)
                )
                self.assertIn(limit, ended.limit)
                self.assertIsNone(ended.returncode)
                self.assertTrue(ends_soon(int((self.root / "child").read_text())))

    def test_a_child_left_behind_is_killed(self) -> None:
        leave = (
            "import subprocess, sys\n"
            "print(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']).pid)"
        )
        self.assertTrue(ends_soon(int(self.program(*python(leave)).output)))

    def test_missing_program_is_a_clear_error(self) -> None:
        with self.assertRaisesRegex(AdapterError, "cannot start 'no-such-agent'"):
            self.program("no-such-agent")

    def test_stop_interrupts_a_running_program(self) -> None:
        stop = threading.Event()
        stop.set()
        with self.assertRaises(process.Stopped):
            self.program(*python("import time; time.sleep(20)"), stop=stop)


class AnswerTest(unittest.TestCase):
    def read(self, output: str, code: int | None = 0, **settings: Any) -> AgentAnswer:
        return read_answer(process.Finished(code, output, "", ""), CommandAgent(("x",), **settings))

    def test_last_decision_wins_and_prose_is_ignored(self) -> None:
        answer = self.read('I see {"decision": "done"} but\n{"decision": "split", "parts": ["a", "b"]} bye')
        self.assertEqual((answer.decision, answer.parts), ("split", ("a", "b")))

    def test_answer_wrapped_by_the_agent_program(self) -> None:
        inner = 'Finished. {"decision": "question", "text": "Which?"}'
        output = json.dumps({"type": "result", "result": inner, "usage": {"cost": 0.25}})
        answer = self.read(output, text_field="result", cost_field="usage.cost")
        self.assertEqual((answer.decision, answer.text, answer.cost), ("question", "Which?", 0.25))

    def test_bad_answers_stay_empty(self) -> None:
        for output in (
            "",
            "[]",
            '{"decision": "maybe"}',
            '{"decision": ["done"]}',
            '{"a":' * 2000,
            '{"cost": NaN}',
        ):
            answer = self.read(output)
            self.assertEqual(
                (answer.ending, answer.decision, answer.cost), ("finished", "", None), output[:30]
            )
        self.assertIsNone(self.read('{"cost": -1}').cost)

    def test_output_full_of_broken_objects_is_read_in_time(self) -> None:
        started = time.monotonic()
        for noise in ('{"a":' * 50_000, '{"' * 500_000):
            self.assertEqual(self.read(noise + '" {"decision": "done"}').decision, "done")
        self.assertLess(time.monotonic() - started, 10)

    def test_unavailable_exit_is_not_a_crash(self) -> None:
        self.assertEqual(self.read("", 75, unavailable_exit=(75,)).ending, Ending.UNAVAILABLE)
        self.assertEqual(self.read("", 75).ending, Ending.CRASHED)


class TreeTest(FolderTest):
    def test_patterns_respect_folders(self) -> None:
        self.assertTrue(matches_any("src/a/b.py", ["src/**"]))
        self.assertTrue(matches_any("b.py", ["**/*.py"]))
        self.assertFalse(matches_any("src/a/b.py", ["src/*.py"]))
        self.assertFalse(matches_any("srcx/b.py", ["src/**"]))

    def test_changes_include_mode_links_and_removals(self) -> None:
        Tree({"a": "1", "b": "2", "c": "3", "d": "4"}).place(self.root)
        before = fingerprints(self.root)
        (self.root / "a").chmod(0o755)
        (self.root / "b").unlink()
        (self.root / "c").unlink()
        (self.root / "c").symlink_to("a")
        changed = ("b", "c") if sys.platform == "win32" else ("a", "b", "c")  # Windows keeps no such mode.
        self.assertEqual(changed_paths(before, fingerprints(self.root)), changed)


class StatisticsTest(unittest.TestCase):
    def test_exact_value_matches_a_known_table(self) -> None:
        # Two sides of five runs, all passed against none: 2 of the 252 equally likely splits.
        self.assertAlmostEqual(exact_p_value([CaseCount(5, 0, 5)]), 2 / 252)
        self.assertEqual(exact_p_value([CaseCount(5, 3, 3)]), 1.0)
        self.assertEqual(exact_p_value([CaseCount(5, 5, 5), CaseCount(5, 0, 0)]), 1.0)

    def test_cases_are_compared_inside_themselves(self) -> None:
        easy_and_hard = [CaseCount(10, 10, 10), CaseCount(10, 0, 4)]
        self.assertAlmostEqual(exact_p_value(easy_and_hard), exact_p_value([CaseCount(10, 0, 4)]))

    def test_order_of_cases_changes_nothing(self) -> None:
        counts = [CaseCount(6, index % 5, (index * 3) % 7) for index in range(12)]
        shuffled = random.Random(1).sample(counts, len(counts))
        self.assertAlmostEqual(exact_p_value(counts), exact_p_value(shuffled))
        self.assertEqual(difference(counts, 0.05), difference(shuffled, 0.05))

    def test_equal_sides_are_rarely_called_different_even_when_read_many_times(self) -> None:
        generator = random.Random(7)
        alarms = 0
        for _ in range(400):
            passes = [[0, 0] for _ in range(6)]
            for look in range(1, 6):
                for case in passes:
                    for side in (0, 1):
                        case[side] += sum(generator.random() < 0.6 for _ in range(4))
                counts = [CaseCount(4 * look, *case) for case in passes]
                if exact_p_value(counts) <= error_rate_for_look(0.05, look):
                    alarms += 1
                    break
        self.assertLessEqual(alarms / 400, 0.05)

    def test_planned_runs_usually_find_the_difference(self) -> None:
        generator = random.Random(3)
        runs = repetitions_needed([CaseCount(20, 10, 14)] * 6, 0.2, 0.05)
        self.assertTrue(10 < runs < 40, runs)
        found = 0
        for _ in range(200):
            counts = [
                CaseCount(
                    runs,
                    sum(generator.random() < 0.5 for _ in range(runs)),
                    sum(generator.random() < 0.7 for _ in range(runs)),
                )
                for _ in range(6)
            ]
            found += exact_p_value(counts) <= 0.05
        self.assertGreater(found / 200, 0.7)

    def test_one_pair_has_no_interval(self) -> None:
        self.assertIsNone(mean_difference([(1.0, 2.0)], 0.05))

    def test_a_large_campaign_is_fast(self) -> None:
        started = time.monotonic()
        exact_p_value([CaseCount(50, 20, 25)] * 100)
        self.assertLess(time.monotonic() - started, 5)


class VerdictTest(unittest.TestCase):
    def verdict(self, baseline: int, candidate: int, runs: int, rules: Rules = RULES, **changes: Any) -> Any:
        sides = [
            [
                stored(f"case-{case}", number, number < passes, side, **changes)
                for case in range(6)
                for number in range(runs)
            ]
            for side, passes in (("b", baseline), ("c", candidate))
        ]
        return compare(pair_runs(*sides), 6, rules)

    def test_better_and_worse_mirror_each_other(self) -> None:
        self.assertEqual(self.verdict(1, 5, 5).verdict, Verdict.BETTER)
        self.assertEqual(self.verdict(5, 1, 5).verdict, Verdict.WORSE)
        self.assertEqual(self.verdict(5, 1, 5).more_runs, 0)

    def test_few_runs_are_not_enough_and_say_how_many_more(self) -> None:
        result = self.verdict(1, 2, 2)
        self.assertEqual(result.verdict, Verdict.NOT_ENOUGH_DATA)
        self.assertGreater(result.more_runs, 0)
        self.assertEqual(result.more_runs % 2, 0)
        self.assertAlmostEqual(result.more_cost, result.more_runs * 0.1)

    def test_same_needs_enough_runs(self) -> None:
        self.assertEqual(self.verdict(3, 3, 5).verdict, Verdict.NOT_ENOUGH_DATA)
        self.assertEqual(self.verdict(60, 60, 120).verdict, Verdict.SAME)
        for passes in ((12, 11), (11, 12)):  # Only one end of the interval is inside the limit.
            self.assertEqual(self.verdict(*passes, 20).verdict, Verdict.NOT_ENOUGH_DATA, passes)

    def test_later_looks_ask_for_more_proof(self) -> None:
        first, later = self.verdict(1, 3, 5), self.verdict(1, 3, 5, replace(RULES, look=9))
        self.assertEqual((first.verdict, later.verdict), (Verdict.BETTER, Verdict.NOT_ENOUGH_DATA))

    def test_a_side_that_always_crashes_is_not_judged(self) -> None:
        good = [stored("a", number, True) for number in range(20)]
        crashed = [stored("a", number, False, ending=Ending.CRASHED) for number in range(20)]
        result = compare(pair_runs(good, crashed), 1, RULES)
        self.assertEqual(result.verdict, Verdict.NOT_ENOUGH_DATA)
        self.assertIn("every candidate run crashed", result.reason)

    def test_runs_without_a_partner_are_left_out_and_order_does_not_matter(self) -> None:
        baseline = [stored("a", number, number % 2 == 0) for number in range(8)]
        candidate = [stored("a", number, True, cost=number / 7) for number in range(5)]
        expected = compare(pair_runs(baseline, candidate), 1, RULES)
        self.assertEqual(expected.pairs, 5)
        random.Random(2).shuffle(baseline)
        self.assertEqual(compare(pair_runs(baseline, candidate[::-1]), 1, RULES), expected)

    def test_no_runs_still_say_how_many_are_needed(self) -> None:
        result = compare([], 6, RULES)
        self.assertEqual(result.verdict, Verdict.NOT_ENOUGH_DATA)
        self.assertGreater(result.more_runs, 100)


class JudgeTest(FolderTest):
    def judged(self, judge: list[bool]) -> list[RunResult]:
        return [
            stored(
                "a", number, True, checks=(CheckResult("code", True), CheckResult("clear", passed, "", True))
            )
            for number, passed in enumerate(judge)
        ]

    def labels(self, people: list[bool]) -> list[Label]:
        return [Label(f"x/a/{number}", "clear", passed) for number, passed in enumerate(people)]

    def test_agreement_is_measured_beyond_chance(self) -> None:
        half = [True, False] * 10
        self.assertEqual(measure(self.judged(half), self.labels(half), 20, 0.6).kappa, 1.0)
        yes = measure(self.judged([True] * 20), self.labels([True] * 18 + [False] * 2), 20, 0.6)
        self.assertEqual((yes.share, yes.kappa, yes.trusted), (0.9, 0.0, False))
        self.assertFalse(measure(self.judged([True] * 20), self.labels([True] * 20), 20, 0.6).trusted)
        self.assertFalse(measure(self.judged(half), self.labels(half)[:19], 20, 0.6).trusted)

    def test_an_untrusted_judge_never_changes_a_result(self) -> None:
        run = self.judged([False])[0]
        self.assertTrue(run.passed(count_judge=False))
        self.assertFalse(run.passed(count_judge=True))

    def test_broken_labels_are_refused(self) -> None:
        path = self.root / "labels.yaml"
        self.assertEqual(read_labels(path), ())
        one = {"run": "r", "check": "c", "passed": True}
        for content, pattern in (
            ("a: 1", "list of labels"),
            (yaml.safe_dump([one, one]), "already has a label"),
            (yaml.safe_dump([{**one, "passed": "yes"}]), "true or false"),
        ):
            path.write_text(content)
            with self.assertRaisesRegex(ConfigError, pattern):
                read_labels(path)


class ScriptedAgentTest(FolderTest):
    def test_success_is_the_share_of_good_answers_and_repeats_exactly(self) -> None:
        case = load_case(write_case(self.root / "cases"))
        folder = self.root / "place"
        folder.mkdir()

        def good(success: float) -> list[bool]:
            answers = []
            for repetition in range(200):
                (folder / "b.txt").unlink(missing_ok=True)
                (folder / "a.txt").write_text("a\n")
                ScriptedAgent(success).run(Task(case, repetition, folder, ""), threading.Event())
                answers.append((folder / "b.txt").exists() and (folder / "a.txt").read_text() == "a\n")
            return answers

        self.assertEqual(sum(good(1.0)), 200)
        self.assertEqual(sum(good(0.0)), 0)
        self.assertTrue(80 < sum(good(0.5)) < 120)
        self.assertEqual(good(0.5), good(0.5))


if __name__ == "__main__":
    unittest.main()

"""Behavior of whole campaigns: resuming, cost, interruptions, two processes, recording and the command line."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

import yaml

from astronous.common.errors import ConfigError, StateError
from astronous.quality.evaluation import cli, service
from astronous.quality.evaluation.campaign import Campaign, Configuration, plan, run_campaign
from astronous.quality.evaluation.cases import load_case, load_cases
from astronous.quality.evaluation.comparison import Verdict
from astronous.quality.evaluation.model import AgentAnswer, Case, Check, Ending, Task
from astronous.quality.evaluation.record import PastRequest, record
from astronous.quality.evaluation.settings import Settings, load_settings
from astronous.quality.evaluation.store import Ledger, Store
from astronous.quality.evaluation.trees import Tree
from astronous.quality.evaluation.trial import Bench
from tests.support.guide import run_shell
from tests.unit.programs_world import EXISTS, FAILS, STOPPABLE, ask_to_stop, ends_soon, python

ROOT = Path(__file__).resolve().parents[2]
PYTHONPATH = os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])
CASE = {
    "summary": "Adds a file.",
    "request": "Add b.txt.",
    "checks": [{"name": "exists", "command": EXISTS}],
}
ANSWER = """print('{"decision": "done", "text": "ok", "cost": 0.1}')"""
TOUCH = "open('b.txt', 'w').close()"


class CampaignTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.environ = {"ASTRONOUS_HOME": str(self.root / "home")}
        self.store = Store(self.root / "home" / "evaluation")
        self.add_case("case-a")

    def add_case(self, name: str, **changes: Any) -> None:
        (self.root / "cases" / name).mkdir(parents=True)
        (self.root / "cases" / name / "case.yaml").write_text(yaml.safe_dump({**CASE, **changes}))

    def write(self, **changes: Any) -> Path:
        content = {
            "cases": ["cases"],
            "repetitions": 3,
            "parallel": 2,
            "baseline": self.side(),
            "candidate": self.side(TOUCH),
        }
        path = self.root / "small.yaml"
        path.write_text(yaml.safe_dump(content | changes))
        return path

    def side(self, code: str = "", **changes: Any) -> dict[str, Any]:
        """A fake agent that also leaves one file, named by its process, each time it really runs."""
        code = f"import os, time, uuid\n{self.leave('started')}\n{code}\n{ANSWER}"
        return {"command": python(code), "pass_environment": ["PATH"], **changes}

    def leave(self, folder: str) -> str:
        """Code that leaves a file: many programs at once lose lines of one shared file on Windows."""
        (self.root / folder).mkdir(exist_ok=True)
        return f"open(os.path.join({str(self.root / folder)!r}, f'{{os.getpid()}}-{{uuid.uuid4()}}'), 'x').close()"

    def settings(self, **changes: Any) -> Settings:
        return load_settings(self.write(**changes), {}, self.environ)

    def run_quietly(self, **changes: Any) -> service.Answer:
        return service.run(self.settings(**changes), lambda line: None)

    def started(self) -> int:
        return len(list((self.root / "started").iterdir()))


class ResumeTest(CampaignTest):
    def test_finished_runs_are_never_repeated(self) -> None:
        first = self.run_quietly()
        self.assertEqual((self.started(), first.outcome and first.outcome.new_runs), (6, 6))
        again = self.run_quietly()
        self.assertEqual((self.started(), again.comparison), (6, first.comparison))
        self.run_quietly(repetitions=4)
        self.assertEqual(self.started(), 8)

    def test_another_configuration_or_case_runs_again_and_keeps_the_rest(self) -> None:
        self.run_quietly()
        self.run_quietly(candidate=self.side(TOUCH + "; open('c.txt', 'w').close()"))
        self.assertEqual(self.started(), 9)
        (self.root / "cases" / "case-a" / "case.yaml").write_text(
            yaml.safe_dump({**CASE, "request": "Add b.txt now."})
        )
        self.run_quietly()
        self.assertEqual(self.started(), 15)

    def test_reading_after_more_runs_counts_as_another_look(self) -> None:
        self.assertEqual(
            [self.run_quietly(repetitions=n).comparison.look for n in (2, 2, 3, 2)], [1, 1, 2, 1]
        )

    def test_kept_results_name_the_exact_configuration(self) -> None:
        settings = self.settings()
        service.run(settings, lambda line: None)
        fingerprint = settings.campaign.candidate.fingerprint[:16]
        described = json.loads((self.store.folder / "configurations" / f"{fingerprint}.json").read_text())
        self.assertIn(TOUCH, described["command"][2])
        self.assertEqual(len(list((self.store.folder / "runs" / fingerprint).rglob("*.json"))), 3)

    def test_a_corrupt_result_is_reported_and_not_read_as_missing(self) -> None:
        self.run_quietly()
        path = next((self.store.folder / "runs").rglob("*.json"))
        for content in ('{"cut', "{}"):
            path.write_text(content)
            with self.assertRaises(StateError):
                self.run_quietly()
        self.assertEqual(self.started(), 6)


class PlanTest(CampaignTest):
    def test_sides_run_next_to_each_other_and_take_turns_to_go_first(self) -> None:
        self.add_case("case-b")
        planned = list(plan(self.settings().campaign))
        pairs = list(zip(planned[::2], planned[1::2], strict=True))
        for first, second in pairs:
            self.assertEqual((first.case, first.repetition), (second.case, second.repetition))
            self.assertNotEqual(first.configuration.name, second.configuration.name)
        self.assertEqual(sum(first.configuration.name == "baseline" for first, _ in pairs), 3)


class CostTest(CampaignTest):
    def test_campaign_stops_before_it_can_pass_the_limit_and_continues_later(self) -> None:
        stopped = self.run_quietly(cost_limit=0.35, run_cost_limit=0.1).outcome
        assert stopped
        self.assertEqual((stopped.end, stopped.new_runs, stopped.missing_runs), ("cost_limit", 3, 3))
        self.assertLessEqual(stopped.spent, 0.35)
        finished = self.run_quietly(cost_limit=0.6, run_cost_limit=0.1).outcome
        assert finished
        self.assertEqual((finished.end, finished.new_runs, self.started()), ("complete", 3, 6))

    def test_cheap_runs_are_not_blocked_by_their_reservations(self) -> None:
        outcome = self.run_quietly(cost_limit=0.8, run_cost_limit=0.3, parallel=8).outcome
        assert outcome
        self.assertEqual(outcome.end, "complete")

    def test_a_started_run_without_an_end_stays_charged(self) -> None:
        ledger = Ledger(self.root / "ledger.jsonl")
        self.assertEqual(ledger.spent(), 0.0)
        ledger.start("a", 0.5)
        ledger.start("b", 0.5)
        ledger.end("a", 0.1)
        self.assertAlmostEqual(ledger.spent(), 0.6)
        with (self.root / "ledger.jsonl").open("a") as stream:
            stream.write('{"token": "b", "cos')  # A crash in the middle of a write.
        ledger.start("c", 0.2)
        self.assertAlmostEqual(ledger.spent(), 0.8)

    def test_unavailable_agent_stops_the_campaign_and_counts_nothing(self) -> None:
        side = self.side("raise SystemExit(75)", unavailable_exit=[75])
        answer = self.run_quietly(candidate=side, baseline=side | {"timeout": "9m"}, parallel=1)
        assert answer.outcome
        self.assertEqual((answer.outcome.end, answer.outcome.new_runs, self.started()), ("unavailable", 0, 3))
        self.assertEqual((answer.outcome.spent, answer.comparison.pairs), (0.0, 0))

    def test_agent_that_cannot_start_costs_nothing(self) -> None:
        with self.assertRaisesRegex(Exception, "cannot start 'no-such-agent'"):
            self.run_quietly(candidate={"command": ["no-such-agent"]}, parallel=1)
        self.assertLessEqual(self.store.ledger("small").spent(), 0.1)


class InterruptionTest(CampaignTest):
    def start(self, *extra: str) -> "subprocess.Popen[str]":
        return subprocess.Popen(
            [sys.executable, "-m", "astronous.quality.evaluation", "run", "small.yaml", *extra],
            cwd=self.root,
            env={**os.environ, **self.environ, "PYTHONPATH": PYTHONPATH},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **STOPPABLE,
        )

    def wait_for_start(self, count: int) -> None:
        deadline = time.monotonic() + 20
        while self.started() < count:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_killed_campaign_continues_from_the_finished_runs(self) -> None:
        gate = self.root / "gate"
        code = (
            f"if len(os.listdir({str(self.root / 'started')!r})) > 3:\n"
            f"    while not os.path.exists({str(gate)!r}): time.sleep(0.05)\n"
        )
        self.write(baseline=self.side(code), candidate=self.side(code + TOUCH), parallel=1)
        with self.start() as process:
            self.wait_for_start(4)
            process.kill()
        gate.touch()
        with self.start() as process:
            output, errors = process.communicate(timeout=30)
        self.assertEqual(self.started(), 7, errors)
        self.assertIn("3 new runs; the campaign has used 1.10", output)
        self.assertEqual(list(self.store.work_folder.iterdir()), [])

    def test_terminated_campaign_stops_its_agents(self) -> None:
        self.write(baseline=self.side("time.sleep(60)"), candidate=self.side("time.sleep(61)"))
        with self.start() as process:
            self.wait_for_start(2)
            ask_to_stop(process)
            self.assertIn("run again to continue", process.communicate(timeout=20)[1])
            self.assertEqual(process.returncode, 130)
        for left in (self.root / "started").iterdir():
            self.assertTrue(ends_soon(int(left.name.partition("-")[0])))

    def test_second_process_is_refused_and_wastes_nothing(self) -> None:
        gate = self.root / "gate"
        self.write(candidate=self.side(f"while not os.path.exists({str(gate)!r}): time.sleep(0.05)\n{TOUCH}"))
        with self.start() as first:
            self.wait_for_start(1)
            try:
                with self.start() as second:
                    self.assertIn("another campaign is running", second.communicate(timeout=20)[1])
                    self.assertEqual(second.returncode, 2)
            finally:
                gate.touch()
            first.communicate(timeout=30)
        self.assertEqual(self.started(), 6)


class SettingsTest(CampaignTest):
    def test_broken_campaigns_are_refused_with_the_place(self) -> None:
        side = self.side()
        for pattern, changes in (
            ("unknown key 'typo'", {"typo": 1}),
            ("repetitions: must be a whole number", {"repetitions": 0}),
            ("cost_limit: must be above", {"cost_limit": 0}),
            ("cost_limit: must be a number", {"cost_limit": float("nan")}),
            ("same configuration", {"candidate": side}),
            ("either command or scripted", {"candidate": {}}),
            ("needs a good and a bad solution", {"candidate": {"scripted": {"success": 1.0}}}),
            ("no run could start", {"run_cost_limit": 9.0}),
            (r"\{model\} has no value", {"candidate": {"command": ["x", "{model}"]}}),
            ("rules.md does not exist", {"candidate": {"command": ["x", "{folder}/rules.md"]}}),
            ("version_command: failed", {"candidate": {**side, "version_command": FAILS}}),
            ("unavailable_exit", {"candidate": {**side, "unavailable_exit": ["75"]}}),
            ("quote numbers", {"candidate": {**side, "settings": {"model": 4}}}),
            ("has no case.yaml", {"cases": ["nowhere"]}),
        ):
            with self.subTest(pattern), self.assertRaisesRegex(ConfigError, pattern):
                self.settings(**changes)

    def test_everything_that_changes_behavior_changes_the_fingerprint(self) -> None:
        (self.root / "rules.md").write_text("one")
        side = {"command": ["x", "--rules={folder}/rules.md", "{model}"], "settings": {"model": "a"}}

        def fingerprint(**changes: Any) -> str:
            return self.settings(candidate=side | changes).campaign.candidate.fingerprint

        original = fingerprint()
        self.assertEqual(original, fingerprint())
        variants = {
            fingerprint(settings={"model": "b"}),
            fingerprint(environment={"LEVEL": "high"}),
            fingerprint(timeout="1m"),
            fingerprint(version_command=python("print(2.0)")),
            fingerprint(files=["cases"]),
            self.settings(candidate=side, answer_instructions="Other.").campaign.candidate.fingerprint,
        }
        (self.root / "rules.md").write_text("two")
        variants.add(fingerprint())
        self.assertEqual(len(variants - {original}), 7)

    def test_values_of_the_environment_are_never_written(self) -> None:
        self.run_quietly(candidate=self.side(TOUCH, environment={"KEY": "very-private"}))
        for path in self.store.folder.rglob("*.json*"):
            self.assertNotIn("very-private", path.read_text())

    def test_user_configuration_sits_between_defaults_and_campaign(self) -> None:
        config = self.root / "home" / "config"
        config.mkdir(parents=True)
        (config / "evaluation.yaml").write_text("{parallel: 7, repetitions: 9}")
        campaign = self.settings().campaign
        self.assertEqual((campaign.parallel, campaign.repetitions, campaign.cost_limit), (2, 3, 5.0))


class JudgedCampaignTest(CampaignTest):
    def test_judge_counts_only_after_people_agree_with_it(self) -> None:
        self.add_case("judged", checks=[*CASE["checks"], {"name": "clear", "judge": "Is b.txt full?"}])
        script = (
            "import json, sys; q = json.load(sys.stdin); "
            "print(json.dumps({'passed': '+full' in q['changes'], 'cost': 0.01}))"
        )
        changes = {
            "baseline": self.side(TOUCH),
            "candidate": self.side("open('b.txt', 'w').write('full')"),
            "judge": {"command": ["{python}", "-c", script]},
            "repetitions": 10,
        }
        before = self.run_quietly(**changes)
        assert before.agreement and before.comparison.baseline
        self.assertEqual((before.agreement.labels, before.comparison.baseline.passed), (0, 20))
        runs = [
            json.loads(path.read_text()) for path in (self.store.folder / "runs").rglob("judged-*/*.json")
        ]
        self.assertAlmostEqual(runs[0]["cost"], 0.11)
        labels = [
            {"run": run["run_id"], "check": "clear", "passed": "+full" in run["changes"]} for run in runs
        ]
        (self.root / "labels.yaml").write_text(yaml.safe_dump(labels))
        after = service.compare_stored(self.settings(**changes))
        assert after.agreement and after.comparison.baseline
        self.assertTrue(after.agreement.trusted)
        self.assertEqual((after.comparison.baseline.passed, after.comparison.verdict), (10, Verdict.BETTER))


class RecordTest(CampaignTest):
    def setUp(self) -> None:
        super().setUp()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        self.git("init", "--quiet")
        self.start = self.commit(
            {"code.py": "def one():\n    return 2\n", "old.py": "", "tests/__init__.py": ""}
        )
        test = "import unittest\nfrom code_one import one\n\nclass T(unittest.TestCase):\n    def test_one(self):\n        self.assertEqual(one(), 1)\n"
        (self.repository / "old.py").unlink()
        self.accepted = self.commit({"code_one.py": "def one():\n    return 1\n", "tests/test_one.py": test})

    def git(self, *arguments: str) -> str:
        identity = ("-c", "user.name=a", "-c", "user.email=a@example.com")
        command = ["git", "-C", str(self.repository), *identity, *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict[str, str]) -> str:
        Tree(files).place(self.repository)
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def past(self, **changes: Any) -> PastRequest:
        values: dict[str, Any] = {
            "repository": self.repository,
            "start": self.start,
            "accepted": self.accepted,
            "request": "Move one() to code_one.py and fix it.\n",
            "tests": ("tests/**",),
            "check": ("{python}", "-m", "unittest", "discover", "-s", "tests", "-t", "."),
        }
        return PastRequest(**(values | changes))

    def test_recorded_request_is_a_case_that_proves_itself(self) -> None:
        target = self.root / "past" / "fix-one"
        status = self.git("status", "--porcelain")
        record(self.past(), target)
        case = load_case(target)
        self.assertEqual(case.solutions[0].deleted, ("old.py",))
        self.assertFalse((target / "project" / "tests" / "test_one.py").exists())
        self.assertEqual(self.git("status", "--porcelain"), status)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(["verify", str(target)], self.environ), 0, output.getvalue())

    def test_bad_input_leaves_nothing_behind(self) -> None:
        for pattern, changes in (
            ("unknown commit", {"start": "nothing"}),
            ("failed in", {"start": "--all"}),
            ("changed no file that matches", {"tests": ("spec/**",)}),
            ("request is empty", {"request": " "}),
        ):
            with self.subTest(pattern), self.assertRaisesRegex(ConfigError, pattern):
                record(self.past(**changes), self.root / "past" / "fix-one")
        self.assertFalse((self.root / "past" / "fix-one").exists())
        with self.assertRaisesRegex(ConfigError, "already exists"):
            record(self.past(), self.root / "cases" / "case-a")


class LoadTest(CampaignTest):
    def test_two_thousand_runs_stay_within_bounds(self) -> None:
        """Simulated: the agent is a fake that takes no time; folders, checks, results and ledger are real."""
        running = peak = 0
        lock = threading.Lock()

        class Fake:
            def __init__(self, share: int) -> None:
                self.share = share

            def run(self, task: Task, stop: threading.Event) -> AgentAnswer:
                nonlocal running, peak
                with lock:
                    running += 1
                    peak = max(peak, running)
                decision = "done" if task.repetition % 10 < self.share else "question"
                with lock:
                    running -= 1
                return AgentAnswer(Ending.FINISHED, decision, cost=0.001)

        checks = (Check("does-it", decision=("done",)),)
        # A `.git` in the project skips the three Git processes of each run; other tests cover them.
        project = Tree({".git/HEAD": "", "a.txt": ""})
        cases = tuple(
            Case(f"case-{n:03d}", "", "x", project, (), Tree(), checks, (), f"{n:064d}") for n in range(100)
        )
        sides = [Configuration(str(share), Fake(share), f"{share}" * 64, {}) for share in (5, 7)]
        campaign = Campaign("load", sides[0], sides[1], cases, 10, 100.0, 64, 3)
        bench = Bench(self.store.work_folder, "", (".git",), 0.01, time.monotonic)
        started = time.monotonic()
        with self.store.writing():
            outcome = run_campaign(campaign, self.store, bench, lambda line: None)
        self.assertEqual((outcome.end, outcome.new_runs), ("complete", 2000))
        self.assertAlmostEqual(outcome.spent, 2.0)
        self.assertLessEqual(peak, 64)
        # Windows waits for the disk on each of the 6,000 safe writes, and the runner took 63 s when busy.
        self.assertLess(time.monotonic() - started, 120 if sys.platform == "win32" else 60)
        self.assertEqual(len({planned.run_id for planned in plan(campaign)}), 2000)


class GuideTest(unittest.TestCase):
    def test_the_guide_works_as_written(self) -> None:
        """Runs the first shell block of the page, line by line, and compares each exit code it promises."""
        page = (ROOT / "docs" / "modules" / "evaluation.md").read_text(encoding="utf-8")
        block = page.split("```sh\n", 1)[1].split("```", 1)[0]
        commands = [line for line in block.splitlines() if line.strip()]
        self.assertGreaterEqual(len(commands), 4)
        with tempfile.TemporaryDirectory() as folder:
            environ = {**os.environ, "ASTRONOUS_HOME": f"{folder}/home", "PYTHONPATH": PYTHONPATH}
            environ["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{environ['PATH']}"
            for command in commands:
                done = run_shell(command, Path(folder), environ)
                self.assertEqual(done.returncode, 0, f"{command}\n{done.stdout}{done.stderr}")
            self.assertIn("BETTER", done.stdout)

    def test_json_output_and_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            environ = {"ASTRONOUS_HOME": name}
            sides = "baseline: {scripted: {success: %s}}\ncandidate: {scripted: {success: %s}}\n"
            (folder / "worse.yaml").write_text(sides % ("1.0", "0.0"))
            (folder / "close.yaml").write_text(sides % ("0.9", "0.8"))
            codes = {}
            for campaign in ("worse", "close", "missing"):
                output = io.StringIO()
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
                    arguments = ["run", str(folder / f"{campaign}.yaml"), "--repetitions", "2", "--json"]
                    codes[campaign] = cli.main(arguments, environ)
                if campaign == "worse":
                    self.assertEqual(json.loads(output.getvalue())["comparison"]["verdict"], "worse")
            self.assertEqual(codes, {"worse": 1, "close": 3, "missing": 2})

    def test_built_in_cases_load_from_the_package(self) -> None:
        self.assertEqual(len(load_cases(["built-in"], Path())), 6)


if __name__ == "__main__":
    unittest.main()

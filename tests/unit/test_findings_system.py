"""The findings module with real Git repositories, programs, processes and its ledger."""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.common.errors import StateError
from astronous.quality.findings import Change, FolderTree, Ledger, Outcome, read_change
from astronous.quality.findings.cli import main
from astronous.quality.findings.errors import FindingError
from astronous.quality.findings.model import Finding, Item, Member
from astronous.quality.findings.process import Limits, run_program
from astronous.quality.programs import visible_variables
from tests.support.guide import run_shell
from tests.unit.programs_world import ends_soon, possible, python
from tests.unit.test_findings import finding

ROOT = Path(__file__).resolve().parents[2]
CHECK = "python3 check.py"
LIMITS = Limits(10, 2000)


def git(folder: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
    command = ["git", "-C", str(folder), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


class SystemTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.shop = self.folder / "web-shop"
        self.shop.mkdir()
        git(self.shop, "init", "-q", "-b", "main")
        self.commit({"cart.py": "def total(price, shipping):\n    return price + shipping\n"})
        self.write({"check.py": "from cart import total\nassert total(2, 3) == 5, total(2, 3)\n"})
        self.commit({})
        git(self.shop, "switch", "-q", "-c", "work")
        self.environ = visible_variables(("PATH",), os.environ) | {
            "ASTRONOUS_HOME": str(self.folder / "home")
        }

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.shop / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def commit(self, files: dict[str, str]) -> str:
        self.write(files)
        git(self.shop, "add", "-A")
        git(self.shop, "commit", "-q", "--allow-empty", "-m", "change")
        return git(self.shop, "rev-parse", "HEAD")

    def review(self, *findings: dict[str, Any], name: str = "review.json") -> str:
        verdict = "CHANGES" if findings else "APPROVE"
        answer = {"verdict": verdict, "summary": "checked", "findings": list(findings)}
        answer["reviewed_sha"] = git(self.shop, "rev-parse", "HEAD")
        (self.folder / name).write_text(json.dumps(answer))
        return str(self.folder / name)

    def run_cli(self, *arguments: str) -> tuple[int, dict[str, Any]]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(arguments, self.environ)
        return code, json.loads(output.getvalue() or errors.getvalue())

    def settle(self, *findings: dict[str, Any], risk: str = "low") -> tuple[int, dict[str, Any]]:
        place = ("--repository", str(self.shop), "--base", "main", "--risk", risk, "--request", "R1")
        return self.run_cli("settle", *place, "--review", f"code:provider-a={self.review(*findings)}")

    def configure(self, text: str) -> None:
        path = self.folder / "home" / "config" / "findings.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


class CommandLineTest(SystemTest):
    def test_three_broken_commits_end_with_a_person_and_an_answer_closes_the_finding(self) -> None:
        for number, expected in ((1, 1), (2, 1), (3, 3)):
            self.commit({"cart.py": f"def total(price, shipping):\n    return price  # try {number}\n"})
            code, outcome = self.settle(finding(line=2, anchor=CHECK))
            self.assertEqual(code, expected)
        (item,) = outcome["items"]
        self.assertEqual(item["status"], "person")
        answer = ("--finding", item["id"], "--by", "owner", "--reason", "shipping is free now")
        self.assertEqual(self.run_cli("answer", "--request", "R1", *answer)[0], 0)
        code, outcome = self.settle(finding(line=2, anchor=CHECK))
        self.assertEqual((code, outcome["items"][0]["status"]), (0, "repeated"))

    def test_a_failure_that_the_base_already_has_does_not_block(self) -> None:
        git(self.shop, "switch", "-q", "main")
        self.commit({"check.py": "assert False, 'old'\n"})
        git(self.shop, "switch", "-q", "-C", "work")
        self.commit({"page.py": "page = 1\n"})
        code, outcome = self.settle(finding(file="page.py", line=1, anchor=CHECK))
        self.assertEqual((code, outcome["items"][0]["status"]), (0, "preexisting"))

    def test_the_repository_stays_as_it_was(self) -> None:
        self.commit({"cart.py": "def total(price, shipping):\n    return price\n"})
        self.write({"draft.py": "not committed"})
        git(self.shop, "add", "draft.py")
        before = git(self.shop, "status", "--porcelain"), git(self.shop, "worktree", "list")
        self.settle(
            finding(line=2, anchor="python3 -c \"open('cart.py', 'w').write(''); raise SystemExit(1)\"")
        )
        self.assertEqual(
            (git(self.shop, "status", "--porcelain"), git(self.shop, "worktree", "list")), before
        )

    def test_the_guard_refuses_a_destructive_command(self) -> None:
        self.commit({"page.py": "page = 1\n"})
        _, outcome = self.settle(finding(file="page.py", line=1, anchor="git push --force origin main"))
        self.assertEqual(outcome["items"][0]["status"], "refused")

    def test_a_second_provider_is_asked_through_its_program(self) -> None:
        program = self.folder / "ask.py"
        program.write_text(
            "import json, sys\nquestion = json.load(sys.stdin)\n"
            "print(json.dumps({'verdict': 'APPROVE', 'summary': 'fine', 'findings': [], 'reason': 'safe',"
            " 'reviewed_sha': question['subject'].get('commit', '')}))\n"
        )
        self.configure(f"advisers: {{provider-b: [{sys.executable}, {program}]}}\n")
        self.commit({"cart.py": "def total(price, shipping):\n    return price\n"})
        code, outcome = self.settle(finding(line=2, anchor=CHECK), risk="high")
        self.assertEqual((code, outcome["second_opinion"]["verdict"]), (1, "APPROVE"))
        self.assertEqual(outcome["disagreements"][0]["settled"], "CHANGES")
        plan = self.folder / "plan.md"
        plan.write_text("Move the accounts table.")
        arguments = (
            "plan",
            "--request",
            "R1",
            "--plan",
            str(plan),
            "--risk",
            "high",
            "--author",
            "provider-a",
        )
        code, opinion = self.run_cli(*arguments)
        self.assertEqual((code, opinion["provider"], opinion["reason"]), (0, "provider-b", "safe"))
        program.write_text("raise SystemExit(1)")
        self.assertEqual(self.run_cli(*arguments)[1]["reason"], "safe", "a stored opinion is not asked again")
        self.assertEqual(self.run_cli(*arguments[:-1], "provider-c")[0], 3)
        self.assertEqual(self.run_cli(*arguments[:-1], "provider-b")[1]["provider"], "")

    def test_the_same_facts_return_the_stored_round_and_a_doubt_is_tried_again(self) -> None:
        self.commit({"page.py": "page = 1\n"})
        counter = self.folder / "count"
        script = f"python3 -c \"open('{counter.as_posix()}', 'a').write('x'); raise SystemExit(1)\""
        proof = finding(file="page.py", line=1, anchor=script, axis="criterion")
        self.assertEqual(self.settle(proof), self.settle(proof))
        self.assertEqual(counter.read_text(), "x")
        missing = finding(file="page.py", line=1, anchor=str(self.folder / "tool"))
        self.assertEqual(self.settle(missing, finding(anchor="true", line=90, problem="slow"))[0], 3)
        (self.folder / "tool").symlink_to(shutil.which("true") or "/bin/true")
        self.assertEqual(self.settle(missing, finding(anchor="true", line=90, problem="slow"))[0], 0)

    def test_two_processes_that_settle_the_same_commit_leave_one_round(self) -> None:
        self.commit({"cart.py": "def total(price, shipping):\n    return price\n"})
        given = f"code:provider-a={self.review(finding(line=2, anchor=CHECK))}"
        place = ("--repository", str(self.shop), "--base", "main", "--request", "R1", "--review", given)
        command = [sys.executable, "-m", "astronous.quality.findings", "settle", *place]
        environ = self.environ | {"PYTHONPATH": str(ROOT / "src")}
        both = [subprocess.Popen(command, env=environ, stdout=subprocess.PIPE) for _ in range(2)]
        outputs = [process.communicate(timeout=60)[0] for process in both]
        self.assertEqual([process.returncode for process in both], [1, 1])
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(self.run_cli("scores")[1]["reviewers"][0]["confirmed"], 1)

    def test_unusable_input_exits_2_and_says_why(self) -> None:
        place = ("--repository", str(self.shop), "--request", "R1")
        good = f"code:provider-a={self.review()}"
        cases = {
            ("settle", *place, "--base", "nowhere", "--review", good): "nowhere",
            ("settle", *place, "--base", "main", "--review", "code.json"): "ROLE:PROVIDER=FILE",
            ("settle", *place, "--base", "main", "--review", "code:a=/nonexistent"): "nonexistent",
            ("settle", *place, "--base", "--output=x", "--review", good): "output",
            ("answer", "--request", "R1", "--finding", "abc", "--by", "owner", "--reason", "x"): "abc",
            ("--config", "/nonexistent", "scores"): "--config",
        }
        for arguments, message in cases.items():
            with self.subTest(arguments), contextlib.suppress(SystemExit):
                code, result = self.run_cli(*arguments)
                self.assertEqual(code, 2)
                self.assertIn(message, result["error"])

    def test_scores_compare_confirmed_with_turned_down(self) -> None:
        self.commit({"cart.py": "def total(price, shipping):\n    return price\n"})
        self.settle(
            finding(line=2, anchor=CHECK),
            finding(line=1, anchor="true", problem="unclear name"),
            finding(line=1, anchor="", problem="bad taste everywhere"),
        )
        _, result = self.run_cli("scores")
        (score,) = result["reviewers"]
        self.assertEqual((score["confirmed"], score["turned_down"], score["confirmed_share"]), (1, 2, 0.333))

    def test_the_five_minute_guide_works_as_written(self) -> None:
        guide = (ROOT / "docs" / "modules" / "findings.md").read_text(encoding="utf-8")
        script = "\n".join(re.findall(r"```sh\n(.*?)```", guide, re.DOTALL))
        environ = self.environ | {"PYTHONPATH": str(ROOT / "src"), "HOME": str(self.folder)}
        environ["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{environ['PATH']}"
        done = run_shell(script, self.folder, environ)
        self.assertIn('"status": "confirmed"', done.stdout, done.stderr)
        self.assertIn('"verdict": "CHANGES"', done.stdout)
        self.assertIn('"confirmed_share"', done.stdout)
        self.assertNotIn('"error"', done.stderr)


class RepositoryTest(SystemTest):
    def test_odd_names_removed_lines_and_type_changes_are_read(self) -> None:
        self.commit({"old.txt": "1\n2\n3\n4\n", "kind.txt": "text\n"})
        git(self.shop, "branch", "-f", "main")
        (self.shop / "kind.txt").unlink()
        (self.shop / "kind.txt").symlink_to("old.txt")
        (odd,) = possible('a "b"\tc.py') or ["a 'b' ü.py"]
        self.commit({"old.txt": "1\n2\n4\n", odd: "x\n", "café.py": "diff --git a/x b/x\n@@ -1 +1 @@\n"})
        for option in ("noprefix", "mnemonicPrefix"):
            git(self.shop, "config", f"diff.{option}", "true")
        change = read_change(self.shop, "main", "HEAD")
        self.assertEqual(change.files["old.txt"], ((2, 3),))
        self.assertEqual(change.files[odd], ((1, 1),))
        self.assertEqual(change.files["café.py"], ((1, 2),))
        self.assertIn("kind.txt", change.files)

    def test_inherited_git_variables_do_not_point_at_another_repository(self) -> None:
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.folder / "elsewhere")}):
            self.assertEqual(read_change(self.shop, "main", "HEAD").files, {})

    def test_a_folder_without_git_is_an_error(self) -> None:
        with self.assertRaises(FindingError):
            read_change(self.folder, "main", "HEAD")


class ProgramTest(SystemTest):
    def tree(self, policy: str = "") -> FolderTree:
        return FolderTree(
            self.shop, visible_variables(("PATH",), os.environ), LIMITS, 100, lambda argv, folder: policy
        )

    def test_a_program_that_hangs_is_killed_with_its_children(self) -> None:
        marker = self.folder / "alive"
        late = f"import time; time.sleep(1.5); open({str(marker)!r}, 'w').close()"
        family = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', sys.argv[1]])\n"
        started = time.monotonic()
        done = run_program(
            [*python(family + "time.sleep(30)"), late], self.folder, self.environ, Limits(0.8, 100)
        )
        self.assertIsNone(done.code)
        self.assertLess(time.monotonic() - started, 5)
        time.sleep(2.2)
        self.assertFalse(marker.exists())

    def test_errors_belong_to_a_failure_but_not_to_an_answer(self) -> None:
        noisy = python("import sys; sys.exit('wrong')")
        self.assertIn("wrong", self.tree().run(noisy).trace)
        self.assertEqual(run_program(noisy, self.folder, self.environ, LIMITS, "question").output, "")

    def test_a_child_left_behind_does_not_hold_the_answer(self) -> None:
        leave = (
            "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "print('done')"
        )
        started = time.monotonic()
        done = run_program(python(leave), self.folder, self.environ, LIMITS)
        self.assertEqual((done.code, done.output.split()), (0, ["done"]))
        self.assertLess(time.monotonic() - started, 5)

    @unittest.skipIf(sys.platform == "win32", "reason: no child leaves the job object on Windows")
    def test_a_child_that_left_the_group_does_not_hold_or_hide_the_answer(self) -> None:
        leave = (
            "import subprocess, sys\n"
            "child = [sys.executable, '-c', 'import time; time.sleep(8)']\n"
            "subprocess.Popen(child, start_new_session=True); print('done')"
        )
        started = time.monotonic()
        done = run_program(python(leave), self.folder, self.environ, LIMITS)
        self.assertEqual((done.code, done.output), (0, "done\n"))
        self.assertLess(time.monotonic() - started, 5)

    def test_a_program_that_never_stops_printing_is_ended_with_its_children(self) -> None:
        note = self.folder / "child"
        code = (
            "import os, subprocess, sys\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(note)!r}, 'w').write(str(child.pid))\n"
            "while True: os.write(1, b'y' * 65536)"
        )
        started = time.monotonic()
        done = run_program(python(code), self.folder, self.environ, Limits(2, 100))
        self.assertEqual((done.code, done.output), (None, "stopped after 2 s"))
        self.assertLess(time.monotonic() - started, 20)
        self.assertTrue(ends_soon(int(note.read_text())))

    def test_only_the_end_of_a_long_output_is_kept(self) -> None:
        script = "import sys; sys.stdout.write('x' * 5_000_000 + 'end')"
        done = run_program([sys.executable, "-c", script], self.folder, self.environ, LIMITS)
        self.assertEqual((len(done.output), done.output[-3:]), (2000, "end"))

    def test_a_large_question_reaches_a_program_that_answers_early(self) -> None:
        text = "q" * 3_000_000
        echo = [sys.executable, "-c", "import sys; print(len(sys.stdin.read()))"]
        self.assertEqual(run_program(echo, self.folder, self.environ, LIMITS, text).output.strip(), "3000000")
        self.assertEqual(
            run_program(python("print('no')"), self.folder, self.environ, LIMITS, text).output.strip(), "no"
        )

    def test_exit_codes_tell_a_failure_from_a_machine_problem(self) -> None:
        crash = "import ctypes, faulthandler; faulthandler.disable(); ctypes.string_at(0)"
        codes = {"exit(0)": "passed", "exit(3)": "failed", "exit(127)": "unknown"}
        expected = {f"import sys; sys.{code}": result for code, result in codes.items()} | {crash: "failed"}
        for code, result in expected.items():
            with self.subTest(code):
                self.assertEqual(self.tree().run(python(code)).result, result)
        self.assertEqual(self.tree().run(["no-such-program"]).result, "unknown")
        self.assertEqual(self.tree("no").run(python("pass")).result, "forbidden")

    def test_two_equal_failures_have_one_trace_and_different_numbers_do_not(self) -> None:
        def trace(text: str) -> str:
            return self.tree().run(python(f"print({text!r}); raise SystemExit(1)")).trace

        self.assertEqual(
            trace(f"{self.shop}/a.py line 4 at 0x7f in 0.12s"), trace("/a.py line 9 at 0x8a in 3.40s")
        )
        self.assertNotEqual(trace("3 failed"), trace("100 failed"))

    def test_a_command_sees_only_the_listed_variables(self) -> None:
        self.assertNotIn(
            "ASTRONOUS_HOME",
            self.tree().run(python("import os; print(*os.environ); raise SystemExit(1)")).trace,
        )

    def test_reading_stays_inside_the_project_and_its_limit(self) -> None:
        (self.folder / "secret").write_text("secret")
        (self.shop / "link").symlink_to(self.folder / "secret")
        self.write({"long.txt": "x" * 500})
        self.assertIsNone(self.tree().read("link"))
        self.assertIsNone(self.tree().read("../secret"))
        self.assertIsNone(self.tree().read("missing\0"))
        self.assertEqual(len(self.tree().read("long.txt") or ""), 100)


class LedgerTest(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "findings.db"
        self.now = 1_000_000.0
        self.ledger = Ledger(self.path, lambda: self.now, keep_days=10)

    def test_old_rounds_are_dropped(self) -> None:
        self.ledger.save(outcome("R1", "a"), "facts")
        self.now += 11 * 86400
        self.ledger.save(outcome("R2", "b"), "facts")
        self.assertEqual(self.ledger.history("R1", "z").rounds, [])
        self.assertEqual(self.ledger.scores(100)[0].confirmed, 1)

    def test_a_round_settled_again_replaces_itself_and_sees_only_what_came_before(self) -> None:
        for commit in ("a", "b", "c", "b"):
            self.ledger.save(outcome("R1", commit), "facts")
        self.assertEqual([past["commit"] for past in self.ledger.history("R1", "b").rounds], ["a"])
        self.assertEqual(len(self.ledger.history("R1", "d").rounds), 3)
        self.assertEqual(self.ledger.scores(1)[0].confirmed, 3)

    def test_a_duplicate_is_scored_by_the_problem_and_a_bad_proof_by_itself(self) -> None:
        settled = outcome("R1", "a")
        (item,) = settled.items
        members = tuple(
            replace(item.members[0], provider=f"provider-{name}", status=status)
            for name, status in (("a", "confirmed"), ("b", "joined"), ("c", "rejected"), ("d", "preexisting"))
        )
        item = replace(item, status="person", members=members)
        self.ledger.save(replace(settled, items=(item,)), "facts")
        found = [(score.confirmed, score.turned_down, score.other) for score in self.ledger.scores(1)]
        self.assertEqual(found, [(1, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])
        self.assertIsNone(self.ledger.scores(1)[3].confirmed_share)

    def test_a_damaged_file_is_an_error_and_not_an_empty_history(self) -> None:
        self.path.write_bytes(b"not a database" * 100)
        with self.assertRaises(StateError):
            self.ledger.history("R1", "a")

    def test_a_crash_in_the_middle_leaves_the_round_absent(self) -> None:
        with self.assertRaises(RuntimeError), self.ledger._open() as database:
            database.execute("INSERT INTO rounds VALUES (1, 'R1', 'a', 'f', '{}', 0)")
            raise RuntimeError("crash")
        self.assertIsNone(self.ledger.stored("R1", "a", "f"))

    def test_processes_that_write_at_once_lose_nothing_even_when_one_is_killed(self) -> None:
        script = (
            "import sys; from pathlib import Path\n"
            "from tests.unit.test_findings_system import outcome\n"
            "from astronous.quality.findings import Ledger\n"
            "ledger = Ledger(Path(sys.argv[1]), lambda: 1e6, 10)\n"
            "for number in range(int(sys.argv[3])):\n"
            "    ledger.save(outcome(sys.argv[2], str(number)), 'facts')\n"
            "    print(number, flush=True)\n"
        )
        environ = os.environ | {"PYTHONPATH": f"{ROOT}:{ROOT / 'src'}"}

        def start(request: str, count: int) -> subprocess.Popen[bytes]:
            command = [sys.executable, "-c", script, str(self.path), request, str(count)]
            return subprocess.Popen(command, cwd=ROOT, env=environ, stdout=subprocess.PIPE)

        writers, victim = [start("R1", 15), start("R2", 15)], start("R3", 100_000)
        assert victim.stdout
        victim.stdout.readline()
        victim.kill()
        saved = len(victim.stdout.read().splitlines()) + 1
        victim.wait()
        victim.stdout.close()
        for writer in writers:
            writer.communicate(timeout=60)
            self.assertEqual(writer.returncode, 0)
        self.assertEqual([len(self.ledger.history(name, "z").rounds) for name in ("R1", "R2")], [15, 15])
        self.assertGreaterEqual(len(self.ledger.history("R3", "z").rounds), min(saved, 100))

    def test_ten_thousand_requests_do_not_slow_one_down(self) -> None:
        with self.ledger._open() as database:
            document = json.dumps(outcome("R", "a").to_dict())
            database.executemany(
                "INSERT INTO rounds (request, commit_id, facts, document, at) VALUES (?, 'a', 'f', ?, ?)",
                ((f"R{number}", document, self.now) for number in range(10_000)),
            )
            database.execute(
                "INSERT INTO scores SELECT number, 'code', 'provider-a', 'confirmed', 1 FROM rounds"
            )
        started = time.perf_counter()
        for number in range(20):
            self.ledger.history(f"R{number}", "b")
            self.ledger.save(outcome(f"R{number}", "b"), "facts")
        self.assertLess(time.perf_counter() - started, 4)
        self.assertEqual(self.ledger.scores(1)[0].confirmed, 10_020)


def outcome(request: str, commit: str) -> Outcome:
    values = finding()
    found = Finding(reviewer="code", provider="provider-a", **values)
    member = Member("code", "provider-a", "confirmed", "fails", "evidence", "key", "problem")
    item = Item("evidence", "confirmed", True, "fails", "code", found, (member,))
    return Outcome(request, Change(commit, "base", {}, 0).commit, "CHANGES", ("confirmed",), (item,))

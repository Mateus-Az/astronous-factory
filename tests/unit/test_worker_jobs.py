"""Every kind of job against a real Git remote in a temporary folder; agents are small shell scripts."""

import errno
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.adapters import AdapterDefinition, Cause, parse_definition
from astronous.execution.workspaces import NoRoomError, WorkspaceError
from astronous.execution.workspaces.model import GitError
from astronous.knowledge.rulebook import OwnerRules
from astronous.observability.output_digest import load_settings as load_digest_settings
from astronous.quality.findings import Settler, build_settings
from astronous.quality.roles import load_config
from astronous.safety.secrets_gate import Gate
from astronous.safety.secrets_gate import load_settings as load_secret_rules
from astronous.worker.context import JobContext, StoppedError, Tools
from astronous.worker.copies import Copies
from astronous.worker.facts import RepositoryWatch
from astronous.worker.folders import JobFolders, SessionTrees
from astronous.worker.isolation import Enforced
from astronous.worker.jobs import perform
from astronous.worker.lease import boot_clock
from astronous.worker.model import Job, MachineSettings, Outcome
from astronous.worker.quota import QuotaBoard
from astronous.worker.supervise import StopSignal
from astronous.worker.workspace import Repositories

ROLES, DIGEST = load_config(environ={"ASTRONOUS_HOME": "/nonexistent"}), load_digest_settings()
GATE = Gate(load_secret_rules(), (), date(2030, 1, 1))
READY = {
    "verdict": "READY",
    "summary": "done",
    "criteria_met": [{"criterion": "works", "evidence": "test"}],
}
AGENT = {
    "start": ["sh", "-c", '. "$SCRIPT"'],
    "events": "json_lines",
    "resume": ["sh", "-c", 'echo "$1" >resumed; . "$SCRIPT"', "sh", "{session}"],
    "environment": {"SCRIPT": ""},
    "session": {"field": "session"},
    "quota": {"event": {"type": "limit"}, "pause": "1h"},
    "quota_reading": {"windows": {"week": {"event": {"type": "limits"}, "used": "used"}}},
}


def git(folder: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=test", "-c", "user.email=test@localhost")
    command = ["git", "-C", str(folder), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


class JobCase(unittest.TestCase):
    sandbox = ""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.remote = self.root / "remote.git"
        self.remote.mkdir()
        git(self.remote, "init", "--bare", "--quiet", "--initial-branch=main")
        self.source = self.root / "source"
        self.source.mkdir()
        git(self.source, "init", "--quiet", "--initial-branch=main")
        git(self.source, "remote", "add", "origin", str(self.remote))
        self.base = self.commit("main", {"a.txt": "a\n"}, None)
        repositories = Repositories(self.root / "repositories")
        self.copies = Copies(self.root / "pool", self.root / "work", repositories)
        self.tools = Tools(
            home=self.root / "home",
            repositories=repositories,
            folders=JobFolders(self.root / "work", self.copies.give_back),
            copies=self.copies,
            sessions=SessionTrees(self.root / "sessions"),
            roles=ROLES,
            gate=GATE,
            digest=DIGEST,
            owner=OwnerRules(self.root / "home"),
            settler=Settler(build_settings(), ROLES, {"ASTRONOUS_HOME": str(self.root / "home")}),
            quota=QuotaBoard(),
            clock=boot_clock,
            wall_clock=time.time,
        )
        self.stop = StopSignal()
        self.count = 0

    def commit(self, branch: str, files: dict[str, str], start: str | None) -> str:
        if start:
            git(self.source, "checkout", "--quiet", "-B", branch, start)
        for name, text in files.items():
            (self.source / name).write_text(text)
        git(self.source, "add", "--all")
        git(self.source, "commit", "--quiet", "--message", f"change {branch}")
        git(self.source, "push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}")
        return git(self.source, "rev-parse", "HEAD")

    def claimed(self, kind: str, **spec: Any) -> dict[str, Any]:
        self.count += 1
        workspace = {"repository": str(self.remote), "start_commit": self.base, **spec.pop("workspace", {})}
        body = {"kind": kind, "subject": "request/r-1", "project": "web-shop", "timeout_s": 60, **spec}
        token = f"token-{self.count:02}-abcdefghij"
        return {
            "key": f"request/r-1/{kind}/{self.count}",
            "token": token,
            "spec": {**body, "workspace": workspace},
        }

    def agent(self, script: str) -> AdapterDefinition:
        source = self.root / f"script-{self.count}"
        source.write_text(script)
        return parse_definition("agent", {**AGENT, "environment": {"SCRIPT": str(source)}})

    def context(self, claimed: dict[str, Any], script: str = "") -> JobContext:
        def await_lease(stop: StopSignal) -> None:
            if stop.is_set():
                raise StoppedError(stop.reason)

        settings = MachineSettings({}, {}, (), self.sandbox, {"agent": self.agent(script)}, {})
        folder = self.tools.folders.create(claimed)
        return JobContext(Job.from_dict(claimed), folder, settings, self.tools, self.stop, await_lease)

    def perform(self, kind: str, script: str = "", **spec: Any) -> Outcome:
        return perform(self.context(self.claimed(kind, **spec), script))

    def tip(self, branch: str) -> str:
        return git(self.remote, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}")


class AgentJobTest(JobCase):
    identity = "export GIT_AUTHOR_NAME=a GIT_AUTHOR_EMAIL=a@localhost GIT_COMMITTER_NAME=a GIT_COMMITTER_EMAIL=a@localhost; "

    def build(self, script: str, **spec: Any) -> Outcome:
        given = {"title": "Add b", "text": "Add b.txt", "done_when": "b exists", "areas": ["*"], "round": 1}
        given = spec.pop("input", given)
        fields = {"adapter": "agent", "role": "builder", "access": "write", "account": "account-a", **spec}
        workspace = {"branch": "astronous/r-1", **spec.get("workspace", {})}
        return self.perform(
            "agent", self.identity + script, **{**fields, "input": given, "workspace": workspace}
        )

    def answer(self, verdict: dict[str, Any]) -> str:
        return f"printf %s '{json.dumps(verdict)}' >\"$ASTRONOUS_OUTPUT\""

    def add(self, name: str, text: str = "b") -> str:
        return f"echo '{text}' >{name}; git add .; git commit -qm work; "

    def test_a_builder_delivers_its_commit_on_a_branch_of_its_own(self) -> None:
        outcome = self.build(self.add("b.txt") + self.answer(READY))
        self.assertTrue(outcome.finished, outcome.output)
        self.assertEqual((outcome.output["status"], outcome.output["files"]), ("delivered", ["b.txt"]))
        self.assertEqual(self.tip("astronous/r-1/token-01-abcdefg"), outcome.commit)
        self.assertNotEqual(outcome.commit, self.base)

    def test_ready_without_a_commit_is_no_delivery(self) -> None:
        outcome = self.build(self.answer(READY))
        self.assertEqual((outcome.finished, outcome.cause), (False, Cause.INVALID_OUTPUT))

    def test_text_on_the_screen_is_not_an_answer(self) -> None:
        outcome = self.build(self.add("b.txt") + f"echo '{json.dumps(READY)}'")
        self.assertIs(outcome.cause, Cause.INVALID_OUTPUT)
        self.assertIn("usable answer", outcome.output["reason"])

    def test_a_commit_with_a_secret_never_leaves_the_machine(self) -> None:
        key = "AKIA" + "Q7RZ5TNWY3LKD8XM"
        script = self.add("b.txt", f"key = {key}") + "git rm -q b.txt; " + self.add("c.txt")
        outcome = self.build(script + self.answer(READY))
        self.assertIs(outcome.cause, Cause.INVALID_OUTPUT)
        self.assertIn("b.txt:1", outcome.output["reason"])
        self.assertNotIn(key, json.dumps(outcome.output))
        self.assertEqual(self.tip("astronous/"), "")

    def test_a_planner_returns_its_slices_and_may_leave_no_commit(self) -> None:
        slices = [{"key": name, "title": name, "text": "do it", "areas": [name]} for name in ("a", "b")]
        answer = self.answer({"verdict": "SPLIT", "summary": "two parts", "slices": slices})
        outcome = self.build('cat >"$ASTRONOUS_OUTPUT.prompt"; ' + answer, role="planner", access="read")
        self.assertEqual((outcome.cause, outcome.output["verdict"]), (Cause.OK, "split"), outcome.output)
        self.assertEqual(outcome.output["slices"], slices)
        self.assertEqual(outcome.commit, "")
        (prompt,) = (path.read_text() for path in self.root.glob("work/*/outbox/output.json.prompt"))
        self.assertIn("# Role: planner", prompt)
        self.assertNotIn("[[DIFF]]", prompt)

    def test_a_plan_of_one_slice_is_no_split(self) -> None:
        slices = [{"key": "a", "title": "a", "text": "do it"}]
        outcome = self.build(
            self.answer({"verdict": "SPLIT", "summary": "s", "slices": slices}), role="planner"
        )
        self.assertIs(outcome.cause, Cause.INVALID_OUTPUT)
        self.assertIn("at least two slices", outcome.output["reason"])

    def test_a_blocked_builder_asks_one_question(self) -> None:
        question = {"question": "Which?", "options": ["x", "y"], "recommended": "x", "reason": "smaller"}
        question["blocker"] = "access"
        outcome = self.build(
            self.answer({"verdict": "BLOCKED", "summary": "unclear", "questions": [question]})
        )
        self.assertTrue(outcome.finished)
        self.assertEqual((outcome.output["status"], outcome.output["question"]), ("blocked", "Which?"))

    def test_a_limit_keeps_session_and_commits_and_the_next_try_resumes_there(self) -> None:
        first = self.build(
            self.add("b.txt")
            + 'echo \'{"session":"s-1"}\'; echo draft >draft; echo \'{"type":"limit"}\'; exit 1'
        )
        self.assertEqual((first.cause, first.session, first.not_before_s), (Cause.QUOTA, "s-1", 3600.0))
        self.assertEqual(self.tip("astronous/r-1/token-01-abcdefg"), first.commit)
        second = self.build(
            f"test -e draft && {self.add('c.txt')}{self.answer(READY)}",
            session="s-1",
            workspace={"start_commit": first.commit},
        )
        self.assertTrue(second.finished, second.output)
        self.assertEqual(git(self.remote, "show", f"{second.commit}:resumed"), "s-1")

    def test_quota_an_agent_mentions_is_known_while_it_works(self) -> None:
        with mock.patch.object(self.tools.quota, "add") as add:
            add.side_effect = lambda *_: self.stop.request("the test has seen it")
            outcome = self.build('echo \'{"type":"limits","used":47}\'; exec sleep 60')
        self.assertIs(outcome.cause, Cause.STOPPED)
        account, readings, _ = add.call_args.args
        self.assertEqual((account, readings["week"].used_percent), ("account-a", 47.0))

    def test_an_agent_that_never_writes_is_ended_after_first_output(self) -> None:
        with mock.patch.dict(AGENT, {"first_output": "1s"}):
            outcome = self.build("exec sleep 30", timeout_s=20)
        self.assertEqual((outcome.finished, outcome.cause), (False, Cause.SILENCE))
        self.assertIn("never wrote anything", outcome.output["reason"])

    def test_an_agent_that_wrote_once_is_not_ended_by_first_output(self) -> None:
        with mock.patch.dict(AGENT, {"first_output": "1s"}):
            outcome = self.build("echo starting >&2; sleep 3; exit 7", timeout_s=20)
        self.assertEqual((outcome.cause, outcome.exit_code), (Cause.EXIT, 7))

    def test_a_session_of_another_account_is_not_resumed(self) -> None:
        first = self.build('echo \'{"session":"s-1"}\'; echo draft >draft; exit 1')
        second = self.build("test -e draft || exit 7", session=first.session, account="account-b")
        self.assertEqual(second.exit_code, 7)

    def test_the_next_builder_reads_why_the_work_came_back(self) -> None:
        given = {"title": "Add b", "done_when": "b exists", "round": 1}
        self.build("cat >first; exit 3", input=given)
        back = {"fact": "approval.answer", "value": "reject", "reason": "the button is hidden"}
        self.build("cat >second; exit 3", input={**given, "round": 2, "findings": [back]})
        first, second = (
            next(self.root.glob(f"work/*/tree/{name}")).read_text() for name in ("first", "second")
        )
        self.assertNotIn("PREVIOUS_ROUND", first)
        self.assertIn("approval.answer is reject: the button is hidden", second)

    def test_a_reviewer_judges_the_exact_commit(self) -> None:
        tip = self.commit("work", {"b.txt": "b\n"}, self.base)
        verdict = {"verdict": "APPROVE", "summary": "fine", "reviewed_sha": tip}
        spec = {
            "adapter": "agent",
            "role": "code",
            "access": "read",
            "input": {"title": "Add b", "done_when": ["b exists"]},
            "workspace": {"start_commit": tip, "expected_base": self.base},
        }
        script = f"cat >prompt; grep -q '^+b$' prompt && {self.answer(verdict)}"
        outcome = self.perform("agent", script, **spec)
        self.assertEqual(outcome.output.get("verdict"), "approve", outcome.output)
        old = self.perform("agent", self.answer({**verdict, "reviewed_sha": self.base}), **spec)
        self.assertIs(old.cause, Cause.INVALID_OUTPUT)

    def test_a_review_that_leaves_a_contest_unanswered_is_invalid(self) -> None:
        tip = self.commit("work", {"b.txt": "b\n"}, self.base)
        verdict = {"verdict": "APPROVE", "summary": "fine", "reviewed_sha": tip}
        spec = {
            "adapter": "agent",
            "role": "code",
            "access": "read",
            "input": {"contested": [{"finding": "wrong total", "proof": "a test"}]},
            "workspace": {"start_commit": tip, "expected_base": self.base},
        }
        outcome = self.perform("agent", self.answer(verdict), **spec)
        self.assertIs(outcome.cause, Cause.INVALID_OUTPUT)
        self.assertIn("contested_answers", outcome.output["reason"])

    def test_a_reviewer_of_pictures_sees_those_taken_of_its_commit(self) -> None:
        tip = self.commit("work", {"b.txt": "b\n"}, self.base)
        sha256, fetched = hashlib.sha256(b"picture").hexdigest(), []

        def fetch(digest: str) -> bytes:
            fetched.append(digest)
            return b"picture"

        self.tools = replace(self.tools, fetch_evidence=fetch)
        picture = {"name": "shots/wide.png", "variant": "wide", "sha256": sha256}
        spec = {
            "adapter": "agent",
            "role": "image",
            "access": "read",
            "input": {"title": "Add b", "done_when": ["b exists"], "evidence": [picture]},
            "workspace": {"start_commit": tip, "expected_base": self.base},
        }
        self.perform("agent", "cat >prompt; exit 3", **spec)
        prompt = next(self.root.glob("work/*/tree/prompt")).read_text()
        (stored,) = self.root.glob(f"work/*/outbox/evidence/{sha256}.png")
        self.assertEqual((fetched, stored.read_bytes()), ([sha256], b"picture"))
        self.assertIn(f'{stored.name} | label "shots/wide.png (wide)"', prompt)
        self.tools = replace(self.tools, fetch_evidence=lambda digest: b"another picture")
        damaged = self.perform("agent", "touch started-anyway; exit 3", **spec)
        self.assertEqual((damaged.finished, damaged.cause), (False, Cause.LAUNCH), damaged.output)
        self.assertIn("arrived damaged", damaged.output["reason"])

    def test_the_agent_cannot_push_and_knows_no_remote_address(self) -> None:
        self.build(
            "git push origin HEAD:refs/heads/new && touch pushed; git config --list >config; git add .; exit 3"
        )
        tree = next((self.root / "work").glob("*/tree"))
        self.assertNotIn(str(self.remote), (tree / "config").read_text())
        self.assertFalse((tree / "pushed").exists())


class RefusedSandboxTest(JobCase):
    def test_a_failed_sandbox_asks_for_no_wait_even_when_the_provider_did(self) -> None:
        refused = Enforced({"level": "none"}, Cause.LAUNCH, "no sandbox")
        with mock.patch("astronous.worker.agent_jobs.read_enforced", return_value=refused):
            outcome = self.perform(
                "agent",
                """echo '{"type": "limit"}'""",
                adapter="agent",
                role="builder",
                access="write",
            )
        self.assertEqual((outcome.cause, outcome.not_before_s), (Cause.LAUNCH, None), outcome.output)


class CommandJobTest(JobCase):
    def check(self, *script: str, **spec: Any) -> Outcome:
        steps = [
            {"name": f"step-{number}", "command": ["sh", "-c", text, "sh", "{variant}"]}
            if "$1" in text
            else {"name": f"step-{number}", "command": ["sh", "-c", text]}
            for number, text in enumerate(script)
        ]
        return self.perform("command", steps=steps, **spec)

    def test_a_failed_check_is_an_answer_with_its_output(self) -> None:
        outcome = self.check("echo fine", "echo 'error: a.txt is wrong'; exit 3", "echo never")
        self.assertEqual((outcome.finished, outcome.cause), (True, Cause.EXIT))
        steps = outcome.output["steps"]
        self.assertEqual([step["status"] for step in steps], ["passed", "failed", "skipped"])
        self.assertIn("a.txt is wrong", steps[1]["text"])
        self.assertIn("step-1", outcome.output["reason"])
        # The next builder reads the reason alone, so what was wrong has to be in it.
        self.assertIn("a.txt is wrong", outcome.output["reason"])

    def test_step_that_says_its_machine_failed_is_no_answer_and_shows_its_last_lines(self) -> None:
        outcome = self.check("echo 'build-host does not answer'; exit 75", unavailable=[2, 75])
        self.assertEqual((outcome.finished, outcome.cause), (False, Cause.LAUNCH))
        self.assertEqual(outcome.output["steps"][0]["status"], "unavailable")
        self.assertIn("build-host does not answer", outcome.output["reason"])
        self.assertTrue(self.check("exit 75").finished)

    def use_pool(self, script: str, kind: str = "command", **spec: Any) -> tuple[Outcome, list[str]]:
        """Run a step on a machine of a pool; also return the machine and the run that each call was told."""
        calls = self.root / "calls"
        told = f'echo "$ASTRONOUS_POOL_MACHINE $ASTRONOUS_POOL_RUN" >>"{calls.as_posix()}"; '
        steps = [{"name": "remote", "command": ["sh", "-c", told + script]}]
        with mock.patch("astronous.worker.command_jobs._ASK_AGAIN_S", 0.0):
            outcome = self.perform(kind, steps=steps, unavailable=[75], pool_machine="gpu-a", **spec)
        return outcome, calls.read_text().splitlines()

    def test_lost_pool_machine_is_asked_again_for_the_same_run_and_its_answer_counts(self) -> None:
        mark = self.root / "dropped"
        script = f'test -e "{mark.as_posix()}" || {{ touch "{mark.as_posix()}"; exit 75; }}; echo ok >shot.png; echo t1 >ran.txt'
        outcome, calls = self.use_pool(script, files="*.png", variants=["wide"])
        self.assertEqual((outcome.finished, outcome.cause), (True, Cause.OK), outcome.output)
        self.assertEqual([item.name for item in outcome.evidence], ["shot.png"])
        self.assertEqual((len(calls), len(set(calls))), (2, 1))
        self.assertRegex(calls[0], r"^gpu-a [0-9a-f]{16}$")
        self.assertNotIn("token", calls[0])

    def test_missing_pool_machine_is_asked_twice_and_then_left_for_a_while(self) -> None:
        outcome, calls = self.use_pool("echo 'gpu-a does not answer'; exit 75")
        self.assertEqual((len(calls), outcome.finished, outcome.cause), (2, False, Cause.LAUNCH))
        self.assertTrue(outcome.output["pool_machine_away"])
        self.assertEqual(outcome.not_before_s, 300.0)
        self.assertIn("gpu-a does not answer", outcome.output["reason"])

    def test_red_check_on_a_pool_machine_is_not_asked_again(self) -> None:
        outcome, calls = self.use_pool("exit 1")
        self.assertEqual((len(calls), outcome.finished, outcome.cause), (1, True, Cause.EXIT))
        self.assertNotIn("pool_machine_away", outcome.output)

    def test_required_tests_are_read_where_the_second_try_ran(self) -> None:
        mark = self.root / "dropped"
        script = f'test -e "{mark.as_posix()}" || {{ touch "{mark.as_posix()}"; exit 75; }}; echo t1 >ran.txt'
        required = {"required_tests": ["t1"]}
        with mock.patch("astronous.worker.command_jobs.look", return_value=required):
            outcome, _ = self.use_pool(script, ran="ran.txt")
        self.assertEqual((outcome.finished, outcome.cause), (True, Cause.OK), outcome.output)

    def test_each_run_on_a_pool_machine_has_a_name_of_its_own(self) -> None:
        self.use_pool("true")
        _, calls = self.use_pool("true")
        self.assertEqual(len(set(calls)), 2)

    def test_step_that_judged_the_code_counts_even_if_another_machine_failed(self) -> None:
        script = 'if [ "$1" = phone ]; then echo no host; exit 75; fi; echo red test; exit 1'
        outcome = self.check(script, variants=["desktop", "phone"], unavailable=[75])
        self.assertEqual((outcome.finished, outcome.cause), (True, Cause.EXIT))
        self.assertIn("red test", outcome.output["reason"])
        self.assertNotIn("no host", outcome.output["reason"])

    def test_a_machine_without_room_asks_to_wait_and_a_git_failure_does_not(self) -> None:
        full = OSError(errno.ENOSPC, "No space left on device")
        copying = WorkspaceError("the tree could not be copied")
        copying.__cause__ = shutil.Error([("a", "b", str(full))])
        on_windows = WorkspaceError("the tree could not be copied")
        on_windows.__cause__ = shutil.Error(
            [("a", "b", "[WinError 112] There is not enough space on the disk")]
        )
        kept = NoRoomError("4 copies, 0 of them kept")
        cases = ((kept, True), (full, True), (copying, True), (on_windows, True))
        for error, waits in (*cases, (GitError("unknown revision"), False), (OSError("broken"), False)):
            with self.subTest(error=error), mock.patch.object(self.copies, "check_out", side_effect=error):
                outcome = self.perform("command", steps=[{"name": "check", "command": ["true"]}])
                self.assertEqual((outcome.finished, outcome.cause), (False, Cause.LAUNCH), outcome.output)
                self.assertEqual(bool(outcome.not_before_s), waits)

    def test_a_missing_program_is_no_answer(self) -> None:
        outcome = self.perform("command", steps=[{"name": "check", "command": ["no-such-program"]}])
        self.assertEqual((outcome.finished, outcome.cause), (False, Cause.LAUNCH))

    def gate(self, files: dict[str, str], **precheck: Any) -> tuple[Outcome, bool]:
        """Run a gate on a change of `files` in a request about `a.txt`; also say whether its step ran."""
        mark, tip = self.root / "ran", self.commit("work", files, self.base)
        outcome = self.check(
            f'touch "{mark.as_posix()}"',
            job="gate",
            input={"areas": ["a.txt"]},
            workspace={"start_commit": tip, "expected_base": self.base},
            precheck=precheck,
        )
        return outcome, mark.exists()

    def test_gate_refuses_an_obvious_defect_before_any_step(self) -> None:
        outcome, ran = self.gate({"a.txt": "a\n<<<<<<< ours\n", "AGENTS.md": "be kind\n"})
        self.assertEqual((outcome.finished, outcome.cause, ran), (True, Cause.EXIT, False))
        self.assertIn("a.txt:2 merge-conflict marker", outcome.output["reason"])
        self.assertIn("AGENTS.md protected file changed", outcome.output["reason"])

    def test_gate_tells_files_outside_the_areas_and_refuses_them_when_declared(self) -> None:
        files = {"a.txt": "b\n", "b.txt": "b\n", "CHANGELOG.md": "b\n"}
        outcome, ran = self.gate(files)
        self.assertEqual((outcome.cause, ran), (Cause.OK, True))
        (check,) = outcome.output["precheck"]["checks"]
        self.assertEqual([item["path"] for item in check["items"]], ["CHANGELOG.md", "b.txt"])
        outcome, _ = self.gate(files, areas={"enforced": True, "also": ["*.md"]})
        self.assertIs(outcome.cause, Cause.EXIT)
        self.assertIn("b.txt outside the areas of the request (a.txt)", outcome.output["reason"])
        self.assertNotIn("CHANGELOG", outcome.output["reason"])

    def mirrored_gate(self, script: str, files: dict[str, str] | None = None, **spec: Any) -> Outcome:
        """Run a gate on a change of `a.txt`, which the rules mirror to two tests."""
        tip = self.commit("work", {"a.txt": "b\n", **(files or {})}, self.base)
        mirrors = [{"when": ["a.txt"], "require": ["test_a", "test_b"]}]
        return self.check(
            script,
            job="gate",
            workspace={"start_commit": tip, "expected_base": self.base},
            precheck={"mirrors": mirrors},
            **spec,
        )

    def test_a_mirrored_change_names_its_tests_to_the_gate_command(self) -> None:
        outcome = self.mirrored_gate('echo "$ASTRONOUS_REQUIRED_TESTS"')
        self.assertEqual(outcome.output["steps"][0]["text"].split(), ["test_a", "test_b"])
        self.assertEqual(outcome.output["precheck"]["required_tests"], ["test_a", "test_b"])

    def test_gate_that_skipped_a_required_test_fails_with_its_name(self) -> None:
        outcome = self.mirrored_gate("echo test_a >ran.txt", ran="ran.txt")
        self.assertEqual((outcome.cause, outcome.exit_code), (Cause.EXIT, 1))
        self.assertTrue(outcome.output["reason"].endswith("(not listed in ran.txt): test_b"))
        outcome = self.mirrored_gate('echo "$ASTRONOUS_REQUIRED_TESTS" >ran.txt', ran="ran.txt")
        self.assertIs(outcome.cause, Cause.OK)

    def test_a_list_of_run_tests_that_came_with_the_commit_proves_nothing(self) -> None:
        outcome = self.mirrored_gate("true", {"ran.txt": "test_a\ntest_b\n"}, ran="ran.txt")
        self.assertIs(outcome.cause, Cause.EXIT)
        self.assertIn("test_a, test_b", outcome.output["reason"])

    def test_two_checks_at_once_work_in_folders_with_different_names(self) -> None:
        names = [self.check('basename "$(pwd -P)"').output["steps"][0]["text"].strip() for _ in range(2)]
        self.assertNotEqual(*names)
        self.assertTrue(all(name.startswith("web-shop-") for name in names), names)

    def test_a_job_without_steps_never_passes(self) -> None:
        self.assertFalse(self.perform("command", steps=[]).finished)

    def test_every_variant_must_leave_new_evidence(self) -> None:
        shots = {"variants": ["desktop", "phone"], "files": "shots/{variant}/*.txt"}
        complete = self.check('mkdir -p "shots/$1"; echo "$1" >"shots/$1/one.txt"', **shots)
        self.assertTrue(complete.finished, complete.output)
        self.assertEqual([item.variant for item in complete.evidence], ["desktop", "phone"])
        self.assertEqual(set(complete.files), {item.sha256 for item in complete.evidence})
        partial = self.check('mkdir -p shots/phone; echo "$1" >shots/phone/one.txt', **shots)
        self.assertEqual((partial.finished, partial.cause), (False, Cause.INVALID_OUTPUT))
        self.assertEqual(partial.output["missing"], ["desktop"])

    def test_evidence_that_came_with_the_commit_proves_nothing(self) -> None:
        tip = self.commit("work", {"shot.txt": "old\n"}, self.base)
        outcome = self.check("true", files="shot.txt", workspace={"start_commit": tip})
        self.assertIs(outcome.cause, Cause.INVALID_OUTPUT)

    def frames(self, script: str, start: str = "", **rules: Any) -> Outcome:
        """Run an evidence job whose script leaves the captures of the scene `cart`."""
        scenes = [{"id": "cart", "frame": 1}]
        return self.check(
            f"mkdir -p shots/cart/frames; {script}",
            job="evidence",
            files="shots/**/*",
            workspace={"start_commit": start or self.base},
            visual_check={"captures": "shots", "scenes": scenes, **rules},
        )

    LOG = "echo 'validation summary: errors=0' >shots/cart/log.txt"
    FRAME = (
        "{ printf 'P6\\n64 64\\n255\\n'; awk 'BEGIN {for (i = 0; i < 12288; i++) printf \"%c\", 33 + i % 90}'; }"
        " >shots/cart/frames/frame-1.ppm"
    )

    def test_verdict_about_the_frames_joins_the_evidence(self) -> None:
        outcome = self.frames(f"{self.LOG}; {self.FRAME}")
        self.assertEqual((outcome.cause, outcome.output.get("reason")), (Cause.OK, None))
        self.assertEqual(
            [item.name for item in outcome.evidence][:2], ["visual_check.json", "visual_check.md"]
        )
        self.assertEqual(set(outcome.files), {item.sha256 for item in outcome.evidence})

    def test_frame_with_a_blocking_defect_fails_the_evidence_with_its_report(self) -> None:
        black = "{ printf 'P6\\n64 64\\n255\\n'; head -c 12288 /dev/zero; } >shots/cart/frames/frame-1.ppm"
        outcome = self.frames(f"{self.LOG}; {black}")
        self.assertEqual((outcome.finished, outcome.cause), (True, Cause.EXIT))
        self.assertIn("cart", outcome.output["reason"])
        self.assertIn("visual_check.md", [item.name for item in outcome.evidence])

    def test_missing_or_old_captures_are_no_answer(self) -> None:
        missing = self.frames(self.LOG)
        self.assertEqual((missing.finished, missing.cause), (False, Cause.INVALID_OUTPUT))
        (self.source / "shots/cart").mkdir(parents=True)
        tip = self.commit("work", {"shots/cart/log.txt": "validation summary: errors=0\n"}, self.base)
        old = self.frames(self.FRAME, tip)
        self.assertIs(old.cause, Cause.INVALID_OUTPUT)
        self.assertIn("cart/log.txt", old.output["reason"].replace("\\", "/"))

    def test_project_without_captures_is_not_judged_by_its_frames(self) -> None:
        outcome = self.check("echo x >proof.txt", job="evidence", files="proof.txt", visual_check={})
        self.assertEqual([item.name for item in outcome.evidence], ["proof.txt"])

    def test_evidence_outside_the_tree_is_refused(self) -> None:
        (self.root / "private.txt").write_text("private")
        for files in ("../../../private.txt", str(self.root / "private.txt")):
            self.assertFalse(self.check("true", files=files).finished)
        target = self.root / "new"
        target.write_text("new\n")
        probe = self.root / "probe-link"
        try:
            probe.symlink_to(target)
        except OSError:
            return
        probe.unlink()
        link_code = f"from pathlib import Path; Path('link.txt').symlink_to({target.as_posix()!r})"
        linked = self.check(f'"{Path(sys.executable).as_posix()}" -c "{link_code}"', files="link.txt")
        self.assertEqual((linked.cause, linked.evidence), (Cause.INVALID_OUTPUT, ()))

    def test_secrets_in_the_output_are_hidden(self) -> None:
        key = "AKIA" + "Q7RZ5TNWY3LKD8XM"
        self.assertNotIn(key, json.dumps(self.check(f"echo {key}").output))

    def test_the_time_limit_ends_the_work(self) -> None:
        outcome = self.check("sleep 30", timeout_s=0.3)
        self.assertEqual((outcome.finished, outcome.cause), (False, Cause.TIMEOUT))

    def test_a_stopped_job_starts_nothing(self) -> None:
        self.stop.request("cancelled by a person")
        outcome = self.check("touch /nonexistent/never")
        self.assertIs(outcome.cause, Cause.STOPPED)
        self.assertIn("cancelled by a person", outcome.output["reason"])

    def test_hostile_places_are_refused_before_git_runs(self) -> None:
        for workspace in (
            {"repository": "--upload-pack=touch hacked"},
            {"start_commit": "main"},
            {"branch": "-x"},
            {"branch": "a/../main"},
        ):
            with self.subTest(workspace), self.assertRaisesRegex(Exception, "workspace"):
                Job.from_dict(self.claimed("command", workspace=workspace))


class BatchJobTest(JobCase):
    def members(self, **files: dict[str, str]) -> list[dict[str, str]]:
        return [
            {"id": f"request/{name}", "commit": self.commit(name, changes, self.base)}
            for name, changes in files.items()
        ]

    def batch(self, kind: str, members: list[dict[str, str]], **spec: Any) -> Outcome:
        branch = {"branch": "astronous/b-1"}
        return self.perform(kind, subject="batch/b-1", members=members, workspace=branch, **spec)

    def test_assembled_members_are_one_pushed_commit(self) -> None:
        outcome = self.batch("assemble", self.members(one={"one": "1"}, two={"two": "2"}))
        self.assertTrue(outcome.finished, outcome.output)
        self.assertEqual(self.tip("astronous/b-1/token-01-abcdefg"), outcome.commit)
        self.assertEqual(
            git(self.remote, "ls-tree", "--name-only", outcome.commit).split(), ["a.txt", "one", "two"]
        )

    def test_merges_carry_the_name_git_has_on_this_machine(self) -> None:
        for text, expected in (
            ("[user]\n\tname = Owner\n\temail = owner@example.com\n", "Owner owner@example.com"),
            ("", "astronous worker@localhost"),
        ):
            variables = {"HOME": str(self.root), "XDG_CONFIG_HOME": str(self.root)}
            (self.root / ".gitconfig").write_text(text, encoding="utf-8")
            with self.subTest(expected), mock.patch.dict("os.environ", variables):
                outcome = self.batch("assemble", self.members(**{f"one{len(text)}": {"one": "1"}}))
                self.assertEqual(git(self.remote, "log", "-1", "--format=%cn %ce", outcome.commit), expected)

    def test_a_conflict_names_the_member_and_pushes_nothing(self) -> None:
        outcome = self.batch("assemble", self.members(one={"a.txt": "1\n"}, two={"a.txt": "2\n"}))
        self.assertEqual((outcome.finished, outcome.cause), (True, Cause.EXIT))
        self.assertEqual(outcome.output["culprits"], ["request/two"])
        self.assertEqual(self.tip("astronous/"), "")

    def isolate(self, check: str, names: str = "one two three four five") -> Outcome:
        members = self.members(**{name: {name: "x"} for name in names.split()})
        return self.batch("isolate", members, steps=[{"name": "test", "command": ["sh", "-c", check]}])

    def test_the_builder_of_the_member_that_breaks_reads_what_was_red(self) -> None:
        output = self.isolate("test ! -e four || { echo 'FAIL: test_four'; exit 1; }").output
        self.assertIn("FAIL: test_four", output["reason"])

    def test_the_member_that_breaks_is_found(self) -> None:
        output = self.isolate("test ! -e four").output
        self.assertEqual((output["result"], output["culprits"]), ("found", ["request/four"]))

    def test_a_broken_base_blames_nobody(self) -> None:
        output = self.isolate("test ! -e a.txt || { echo 'FAIL: test_a'; exit 1; }", "one two").output
        self.assertEqual((output["result"], output["culprits"]), ("base_broken", []))
        self.assertIn("FAIL: test_a", output["reason"])

    def test_a_machine_that_fails_while_the_culprit_is_sought_is_no_broken_base(self) -> None:
        members = self.members(one={"one": "x"}, two={"two": "x"})
        check = "test -e two && exit 1; echo 'build-host is away'; exit 75"
        steps = [{"name": "test", "command": ["sh", "-c", check]}]
        outcome = self.batch("isolate", members, steps=steps, unavailable=[75])
        self.assertEqual((outcome.finished, outcome.cause), (False, Cause.LAUNCH))
        self.assertIn("build-host is away", outcome.output["reason"])
        self.assertIsNone(outcome.not_before_s)
        with mock.patch("astronous.worker.command_jobs._ASK_AGAIN_S", 0.0):
            outcome = self.batch("isolate", members, steps=steps, unavailable=[75], pool_machine="gpu-a")
        self.assertEqual((outcome.output["pool_machine_away"], outcome.not_before_s), (True, 300.0))

    def test_a_failure_that_does_not_repeat_blames_nobody(self) -> None:
        output = self.isolate("true", "one two").output
        self.assertEqual((output["result"], output["culprits"]), ("inconclusive", []))

    def merge(self, commit: str) -> Outcome:
        place = {"branch": "main", "start_commit": commit, "expected_base": self.base}
        return self.perform("merge", subject="batch/b-1", workspace=place)

    def test_merge_moves_the_target_once_and_may_be_repeated(self) -> None:
        tip = self.commit("work", {"b.txt": "b\n"}, self.base)
        for _ in range(2):
            outcome = self.merge(tip)
            self.assertEqual((outcome.cause, outcome.commit), (Cause.OK, tip))
        self.assertEqual(self.tip("main"), tip)

    def test_merge_stops_when_the_base_moved(self) -> None:
        tip = self.commit("work", {"b.txt": "b\n"}, self.base)
        moved = self.commit("main", {"c.txt": "c\n"}, self.base)
        outcome = self.merge(tip)
        self.assertEqual((outcome.cause, outcome.output["result"]), (Cause.EXIT, "base_moved"))
        self.assertEqual(self.tip("main"), moved)

    def test_merge_never_removes_work_from_the_target(self) -> None:
        self.base = self.commit("main", {"c.txt": "c\n"}, self.base)
        unrelated = self.commit("work", {"b.txt": "b\n"}, git(self.source, "rev-parse", f"{self.base}~1"))
        self.assertFalse(self.merge(unrelated).finished)
        self.assertEqual(self.tip("main"), self.base)


class CleanUpJobTest(JobCase):
    def test_only_finished_folders_of_the_subject_are_removed(self) -> None:
        folders = self.tools.folders
        finished, running, other = (self.claimed("agent") for _ in range(3))
        other["spec"]["subject"] = "request/r-2"
        created = [folders.create(item) for item in (finished, running, other)]
        folders.close(created[0])
        folders.close(created[2])
        self.assertEqual(folders.leftovers(), {"request/r-1": 1, "request/r-2": 1})
        outcome = self.perform("clean_up")
        self.assertEqual(outcome.output, {"removed": 1})
        self.assertEqual([item.path.exists() for item in created], [False, True, True])


class MovedBaseTest(JobCase):
    def seen(self, known: str) -> dict[str, Any]:
        item = {"project": "web-shop", "repository": str(self.remote), "base": "origin/main"}
        facts = RepositoryWatch(self.tools.repositories).observe({**item, "base_commit": known})
        return {fact.key.rpartition("/")[2]: fact for fact in facts}

    def test_the_files_a_moved_base_changed_are_told_with_its_commit(self) -> None:
        tip = self.commit("main", {"a.txt": "other\n", "b.txt": "b\n"}, self.base)
        self.assertEqual(
            (self.seen(self.base)["base.files"].value, self.seen(self.base)["base.files"].basis),
            (["a.txt", "b.txt"], tip),
        )
        for known in (tip, ""):
            self.assertNotIn("base.files", self.seen(known))

    def test_a_base_that_was_rewritten_is_still_seen(self) -> None:
        self.assertEqual(list(self.seen("f" * 40)), ["base.commit"])


class RepositoryTest(JobCase):
    def test_jobs_in_parallel_share_one_copy(self) -> None:
        commits = [self.commit(f"work-{number}", {"n": f"{number}"}, self.base) for number in range(6)]
        repository = self.tools.repositories.get(str(self.remote))
        threads = [
            threading.Thread(target=repository.check_out, args=(commit, self.root / f"tree-{number}"))
            for number, commit in enumerate(commits)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        found = [(self.root / f"tree-{number}" / "n").read_text() for number in range(6)]
        self.assertEqual(found, [str(number) for number in range(6)])

    def test_a_tree_merges_with_the_rules_the_owner_set_on_the_local_copy(self) -> None:
        ours, theirs = (self.commit(f"side-{text}", {"list.txt": text}, self.base) for text in ("a", "b"))
        repository = self.tools.repositories.get(str(self.remote))
        repository.require([ours, theirs])
        (repository.path / "info").mkdir(exist_ok=True)
        (repository.path / "info" / "attributes").write_text("list.txt merge=ours-wins\n")
        git(repository.path, "config", "merge.ours-wins.driver", "true")
        tree = self.root / "ruled"
        repository.check_out(ours, tree)
        merged = git(tree, "merge-tree", "--write-tree", ours, theirs)
        self.assertEqual(git(tree, "show", f"{merged.splitlines()[0]}:list.txt"), "a")


if __name__ == "__main__":
    unittest.main()

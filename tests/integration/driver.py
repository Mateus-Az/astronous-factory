"""Drives one request through the real modules, as a coordinator would. It decides nothing about the outcome and
translates nothing: what one module writes is what the next one reads."""

import itertools
import json
import signal
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from astronous.common.files import write_json
from astronous.engine.state.model import Execution, Request
from astronous.engine.state.tracker import Lost, NewRequest, Tracker
from astronous.engine.state.transitions import Order
from astronous.planning.context_pack.service import PackRequest
from astronous.planning.decomposer.model import Decision, QueueTask, Task
from astronous.planning.decomposer.planner import decompose
from astronous.planning.decomposer.request import parse_request
from astronous.planning.decomposer.settings import build_settings as build_decomposer
from astronous.planning.decomposer.store import save_decision
from astronous.quality import precheck
from astronous.quality.merge_train import Candidate, CommandRunner, RunRequest
from astronous.quality.merge_train.runner import Scope
from astronous.quality.roles import (
    Assembly,
    Expectations,
    PromptRequest,
    Validation,
    assemble,
    load_config,
    load_texts,
    validate_output,
)
from astronous.routing import model_policy
from astronous.routing.model_policy.policy import BUNDLED_POLICY
from astronous.routing.usage import QuotaRules, Reading, forecast
from astronous.safety import secrets_gate
from tests.integration.world import FactoryCase, branch_diff, git

PROGRAMS = Path(__file__).with_name("programs")
PROVIDER = "provider-a"
KILLED = int(signal.SIGTERM) if sys.platform == "win32" else -int(signal.SIGKILL)
"""What `Popen` reports for an agent that ended itself the hard way."""


@dataclass(frozen=True)
class Session:
    """One scripted run of the builder."""

    files: Mapping[str, str]
    end: str = "answer"


class Driver(FactoryCase):
    tracker: Tracker

    def setUp(self) -> None:
        super().setUp()
        self.open_project()
        self.workers: dict[str, subprocess.Popen[str]] = {}
        self.numbers = itertools.count(1)
        self.tasks: dict[str, Task] = {}
        self.plans: dict[str, Path] = {}
        self.readings: list[Reading] = []
        self.tracker = self.open_tracker(self.is_alive)

    def is_alive(self, handle: str) -> bool:
        return handle in self.workers and self.workers[handle].poll() is None

    def submit(self, text: str) -> Decision:
        """Cut, save and queue a request."""
        settings = build_decomposer(environ={"ASTRONOUS_HOME": str(self.home)})
        queue = [QueueTask(task.id, task.areas) for task in self.tasks.values()]
        decision = decompose(parse_request(text), queue, settings, self.clock())
        self.assertEqual(decision.errors, ())
        plan = save_decision(decision, settings)
        for task in decision.tasks:
            self.tasks[task.id], self.plans[task.id] = task, plan
            self.tracker.create(
                NewRequest(task.id, task.title, depends_on=task.after, risk=task.risk, areas=task.areas)
            )
        return decision

    def choose(self, request_id: str, role: str, attempt: int, account: str | None) -> model_policy.Decision:
        wanted = model_policy.Request(
            "web",
            role,
            self.tasks[request_id].risk,
            request_id,
            attempt,
            project="web-shop",
            account=account,
        )
        accounts = [item.to_dict() for item in forecast(self.readings, (), QuotaRules(), self.clock())]
        write_json(self.home / "usage" / "forecast.json", {"accounts": accounts})
        available = model_policy.load_availability(self.home / "usage" / "forecast.json")
        return model_policy.choose(wanted, model_policy.load_policy(BUNDLED_POLICY), (), available)

    def pack(self, request_id: str, mode: str = "build") -> tuple[dict[str, Any], str]:
        return self.write_pack(PackRequest(request_id, mode), tasks_file=str(self.plans[request_id]))

    def build(self, request_id: str, session: Session) -> tuple[int, Validation]:
        """Run one builder session in the worktree of the request, opening the worktree the first time."""
        worktree = self.worktree_of(request_id)
        if not worktree.exists():
            self.open_worktree(request_id)
        _, pack = self.pack(request_id)
        prompt = self.prompt(request_id, "builder").prompt
        number = str(next(self.numbers))
        script = self.root / f"session-{number}.json"
        script.write_text(json.dumps({"files": session.files, "end": session.end}), encoding="utf-8")
        command = [sys.executable, str(PROGRAMS / "fake_agent.py"), str(script)]
        pipe = subprocess.PIPE
        with subprocess.Popen(command, cwd=worktree, stdin=pipe, stdout=pipe, encoding="utf-8") as worker:
            self.workers[number] = worker
            execution = Execution("builder", handle=number, session=number, worktree=str(worktree))
            self.tracker.start(request_id, execution)
            answer, _ = worker.communicate(f"{pack}\n{prompt}", timeout=30)
        return worker.returncode, validate_output(load_config(), "builder", answer)

    def deliver(self, request_id: str, session: Session) -> Request:
        """Run a session that ends well and hand the branch to the gate."""
        code, answer = self.build(request_id, session)
        self.assertEqual((code, answer.errors), (0, ()))
        self.tracker.finish(request_id, "builder")
        return self.tracker.move(request_id, Order("gate"))

    def prompt(self, request_id: str, role: str) -> Assembly:
        config, task, request = load_config(), self.tasks[request_id], self.requests()[request_id]
        described = PromptRequest(
            role,
            request.round,
            task.risk,
            task.id,
            task.title,
            base="origin/main",
            tip_sha=request.branch.commit,
            criteria=task.criteria,
            scope_areas=task.areas,
            diff_text=branch_diff(self.worktree_of(request_id)),
        )
        return assemble(config, described, load_texts(config.role(role), config), lambda: "nonce")

    def check_gate(self, request_id: str) -> Request:
        """Run the fast checks and the tests; move on with a verdict, or send the work back."""
        worktree, request = self.worktree_of(request_id), self.requests()[request_id]
        fast = precheck.run(precheck.Request(str(worktree)), precheck.load_config(), self.clock)
        gate = secrets_gate.Gate(secrets_gate.load_settings(), (), date(2026, 1, 1))
        secrets = secrets_gate.check_diff(gate, worktree, "origin/main")
        tests = self.runner()(
            RunRequest(0, 1, str(worktree), "origin/main", request.branch.commit, Scope.FULL)
        )
        passed = fast.outcome.value == "approved" and secrets.passed and tests.passed
        if not passed:
            return self.tracker.move(
                request_id, Order("rework", f"tests failed: {', '.join(tests.failures)}")
            )
        proof = self.evidence(fast.to_dict(), "gate.json")
        return self.tracker.move(request_id, Order("review", evidence=(proof,)))

    def review(self, request_id: str) -> Request:
        """Let the scripted reviewer approve the commit it read."""
        request = self.requests()[request_id]
        answer = {"verdict": "APPROVE", "summary": "Read.", "reviewed_sha": request.branch.commit}
        expected = Expectations(tip_sha=request.branch.commit)
        result = validate_output(load_config(), "code", json.dumps(answer), expected)
        self.assertEqual((result.errors, result.exit_code), ((), 0))
        assert result.normalized is not None
        proof = self.evidence(result.normalized, "review.json")
        return self.tracker.move(request_id, Order("batch", evidence=(proof,)))

    def candidates(self) -> list[Candidate]:
        """Describe what waits for a batch."""
        return [
            Candidate(
                item.id,
                item.branch.commit,
                item.risk,
                item.areas,
                item.depends_on,
                item.since,
            )
            for item in self.requests().values()
            if item.stage in ("batch", "tests", "evidence", "approval")
        ]

    def runner(self) -> CommandRunner:
        return CommandRunner([sys.executable, str(PROGRAMS / "run_tests.py")], 30, self.home / "logs")

    def recover(self) -> list[Lost]:
        lost, problems = self.tracker.recover()
        self.assertEqual(problems, [])
        return lost

    def worktree_of(self, request_id: str) -> Path:
        return self.home / "workspaces" / request_id

    def main_commit(self) -> str:
        return git(self.root / "origin.git", "rev-parse", "main")

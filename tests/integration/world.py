"""A small invented project in real Git repositories, and the real modules wired to it. Holds no expectation."""

import json
import os
import subprocess
import tempfile
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest import mock

from astronous.engine.state.evidence import Evidence
from astronous.engine.state.model import Request
from astronous.engine.state.settings import parse_settings as parse_state_settings
from astronous.engine.state.store import RequestStore
from astronous.engine.state.tracker import NewRequest, Tracker
from astronous.engine.state.transitions import Order
from astronous.planning.context_pack.service import PackRequest, build_pack
from astronous.planning.context_pack.settings import build_settings as build_pack_settings
from astronous.planning.context_pack.sources import Runtime, run_git
from astronous.quality.merge_train import Candidate, MergeTrain, RunRequest, RunResult
from astronous.quality.merge_train.runner import Runner, Status
from astronous.quality.merge_train.settings import parse_settings as parse_train_settings

NOW = 1_700_000_000.0
"""In the past, so that a module comparing it with a file time never finds a new file old."""
IDENTITY = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "tester",
    "GIT_AUTHOR_EMAIL": "tester@example.com",
    "GIT_COMMITTER_NAME": "tester",
    "GIT_COMMITTER_EMAIL": "tester@example.com",
}
CART = '''"""The cart of an invented shop."""


def subtotal(prices):
    return sum(prices)


def label(prices):
    return f"{subtotal(prices)} credits"
'''
CART_TEST = """import unittest

from shop import cart


class CartTest(unittest.TestCase):
    def test_subtotal_adds_the_prices(self):
        self.assertEqual(cart.subtotal([1, 2]), 3)
"""
PROJECT = {
    "shop/__init__.py": "",
    "shop/cart.py": CART,
    "tests/__init__.py": "",
    "tests/test_cart.py": CART_TEST,
    "CHANGELOG.md": "# Changes\n\n",
    "requirements.txt": "# runtime packages\n",
}


class Clock:
    """Time that moves only when a test says so."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def git(folder: Path, *arguments: str) -> str:
    command = ["git", "-C", str(folder), *arguments]
    done = subprocess.run(command, check=True, capture_output=True, encoding="utf-8", timeout=30)
    return done.stdout.strip()


def branch_diff(worktree: Path) -> str:
    return git(worktree, "diff", "origin/main...HEAD")


def write_files(folder: Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def all_pass(request: RunRequest) -> RunResult:
    return RunResult(Status.PASSED)


class FactoryCase(unittest.TestCase):
    """A shared `origin`, a clone the factory works in and a data directory, all temporary."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / "home"
        self.clock = Clock()
        environment = {**IDENTITY, "ASTRONOUS_HOME": str(self.home)}
        patch = mock.patch.dict(os.environ, environment)
        patch.start()
        self.addCleanup(patch.stop)

    def open_project(self, files: Mapping[str, str] = PROJECT) -> Path:
        """Create `origin` and the clone; every branch lives in the clone, as in a factory on one machine."""
        origin, self.code = self.root / "origin.git", self.root / "code"
        self.root.joinpath("seed").mkdir()
        git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.root, "clone", "-q", str(origin), str(self.code))
        self.commit(self.code, files, "start")
        git(self.code, "push", "-q", "origin", "HEAD:main")
        git(self.code, "fetch", "-q")
        return self.code

    def open_worktree(self, request_id: str) -> Path:
        folder = self.home / "workspaces" / request_id
        git(self.code, "worktree", "add", "-q", "-b", f"work/{request_id}", str(folder), "origin/main")
        return folder

    def commit(self, folder: Path, files: Mapping[str, str], message: str) -> str:
        write_files(folder, files)
        git(folder, "add", "--all")
        git(folder, "commit", "-q", "-m", message)
        return git(folder, "rev-parse", "HEAD")

    def deliver_branch(self, request_id: str, files: Mapping[str, str]) -> str:
        return self.commit(self.open_worktree(request_id), files, request_id)

    def open_tracker(self, is_alive: Callable[[str], bool] = lambda handle: False) -> Tracker:
        settings = parse_state_settings({"repository": str(self.code)})
        return Tracker(settings, RequestStore(self.requests_dir), self.clock, is_alive)

    @property
    def requests_dir(self) -> Path:
        return self.home / "state" / "requests"

    def requests(self) -> dict[str, Request]:
        """Return the open requests as stored."""
        found, problems = RequestStore(self.requests_dir).load_open()
        self.assertEqual(problems, [])
        return found

    def open_train(
        self, candidates: list[Candidate], runner: Runner = all_pass, **options: Any
    ) -> MergeTrain:
        state_dir = self.home / "merge_train"
        settings = parse_train_settings({"repository": str(self.code), **options}, state_dir)
        return MergeTrain(settings, state_dir, lambda: candidates, runner, self.clock)

    def write_pack(self, request: PackRequest, **options: Any) -> tuple[dict[str, Any], str]:
        """Build a context pack with the packaged defaults plus `options`; return its manifest and its text."""
        runtime = Runtime(self.home, self.root / "user", self.clock(), run_git)
        manifest = build_pack(request, build_pack_settings(options), runtime)
        text = (self.home / "context" / f"{request.task_id}.md").read_text(encoding="utf-8")
        return manifest, text

    def evidence(self, content: Mapping[str, Any], name: str = "verdict.json") -> Evidence:
        """Return what a producer wrote, as the file that `engine.state` reads."""
        self.clock.advance(1)
        return Evidence(name, self.clock(), json.dumps(content))

    def passed(self, request: Request) -> Evidence:
        """Evidence in the words of `engine.state`, for the moves a test is not about."""
        return self.evidence({"commit": request.branch.commit, "round": request.round, "passed": True})

    def bring_to(self, tracker: Tracker, request_id: str, stage: str) -> Request:
        """Create a request and walk it along the default flow to `stage`."""
        request = tracker.create(NewRequest(request_id))
        for step in ("build", "gate", "review", "batch", "tests", "evidence", "approval"):
            if request.stage == stage:
                break
            request = tracker.move(request_id, Order(step, evidence=(self.passed(request),)))
        return request

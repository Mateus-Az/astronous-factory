"""One request from `astronous submit` to the target branch, with every shipped example and the real parts in one process.

Only the world outside is replaced: the agent and the gates are small Python programs, and the project is a
small local repository. `tests/e2e` plays more scenes with separate processes.
"""

import contextlib
import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import yaml

from astronous.config import load
from astronous.coordinator.service import Coordinator
from astronous.execution.workspaces import Pool, Ports, Start, parse_settings, run_command
from astronous.worker.service import WorkerSettings, run
from tests.unit.test_cli_home import CommandTest, example, make_home

TITLE = "Say hello"
IDENTITY = ("-c", "user.name=Agent", "-c", "user.email=agent@example.com")
PATIENCE_S = 60.0
AGENT = f"""
import json, os, pathlib, subprocess, sys

def git(*arguments):
    command = ["git", *{IDENTITY!r}, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

prompt = pathlib.Path(sys.argv[1]).read_text() if len(sys.argv) > 1 else sys.stdin.read()
if prompt.startswith("# Role: builder"):
    pathlib.Path("result.txt").write_text("title: {TITLE}" if "title: {TITLE}" in prompt else "no title")
    git("add", "result.txt")
    git("commit", "--quiet", "--message", "feat: say hello")
    proof = [{{"criterion": "it says hello", "evidence": "result.txt"}}]
    answer = {{"verdict": "READY", "summary": "done", "criteria_met": proof}}
else:
    answer = {{"verdict": "APPROVE", "summary": "read", "findings": [], "reviewed_sha": git("rev-parse", "HEAD")}}
pathlib.Path(os.environ["ASTRONOUS_OUTPUT"]).write_text(json.dumps(answer))
print(json.dumps({{"type": "result"}}))
"""
GATE = """
import pathlib, shutil, sys

if not pathlib.Path("result.txt").stat().st_size:
    sys.exit("result.txt is empty")
for kept in map(pathlib.Path, sys.argv[1:]):
    kept.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile("result.txt", kept)
"""


class ExampleJourneyTest(CommandTest):
    def test_request_goes_from_the_command_line_to_main_in_the_web_site_example(self) -> None:
        self.journey("web-site")

    def test_request_goes_from_the_command_line_to_main_in_the_library_example(self) -> None:
        self.journey("library")

    def test_request_goes_from_the_command_line_to_main_in_the_game_example(self) -> None:
        self.journey("game")

    def test_every_job_takes_its_copy_from_the_pool_and_gives_it_back(self) -> None:
        self.journey("library", pooled=True)
        pool = Pool(self.home / "workspaces", parse_settings({}), Ports(run_command))
        self.assertEqual(len(pool.store.templates()), 1)
        starts = pool.savings.read()["date-library"]
        self.assertNotIn(Start.ALONE, starts)
        self.assertGreaterEqual(sum(item.starts for item in starts.values()), 5)
        self.assertEqual([copy for copy in pool.store.copies() if copy.holder], [])

    def journey(self, name: str, pooled: bool = False) -> None:
        configuration = yaml.safe_load(example(name))
        remote, variants = self.prepare(configuration)
        project = next(iter(configuration["projects"]))
        if pooled:
            configuration["projects"][project]["workspace"] = {"ready": 1}
            for machine in configuration["machines"].values():
                machine["workspaces"] = {"limits": {"keep_free": "1MB"}}
        with self.factory(configuration):
            self.ask(
                "submit",
                project,
                TITLE,
                "--id",
                "r-1",
                "--area",
                "result.txt",
                "--done-when",
                "it says hello",
            )
            question = self.until(lambda: self.ask("questions")["items"], "a question to a person")[0]
            self.assertEqual(self.git(remote, "ls-tree", "--name-only", "main"), "README")
            self.assertEqual({item["variant"] for item in question["evidence"]}, variants)
            stored = [self.home / "evidence" / item["sha256"] for item in question["evidence"]]
            self.assertEqual({path.read_text() for path in stored}, {f"title: {TITLE}"})
            self.ask("answer", question["id"], "approve", f"--basis={question['basis']}", "--by", "owner")
            self.until(lambda: self.ask("status", "r-1")["stage"] == "main", "the request to reach main")
        self.assertEqual(self.git(remote, "rev-parse", "main"), question["basis"])
        self.assertEqual(self.git(remote, "show", "main:result.txt"), f"title: {TITLE}")

    def prepare(self, configuration: dict[str, Any]) -> tuple[Path, set[str]]:
        """Replace what names the outside world; return the remote and the variants the evidence must have."""
        root = self.home.parent
        remote = root / "remote.git"
        self.create_remote(root, remote)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            configuration.setdefault("factory", {})["listen"] = f"127.0.0.1:{probe.getsockname()[1]}"
        agent = root / "agent.py"
        agent.write_text(AGENT)
        gate_program = root / "gate.py"
        gate_program.write_text(GATE)
        for adapter in configuration["adapters"].values():
            by_file = ["{input_file}"] if adapter.get("input") == "file" else []
            adapter["start"] = [sys.executable, str(agent), *by_file]
            adapter.pop("resume", None)
        for name, account in configuration["accounts"].items():
            account["home"] = str(root / name)
        self.drop_sizes(configuration)
        gates = configuration["gates"]
        for gate in gates.values():
            pattern = gate.get("files", "").replace("*", "all")
            check = [sys.executable, str(gate_program)]
            gate["steps"] = {"found": check, **({"kept": [*check, pattern]} if pattern else {})}
        project = next(iter(configuration["projects"].values()))
        project["repository"] = str(remote)
        return remote, set(gates[project["gates"]["evidence"]]["variants"])

    def drop_sizes(self, configuration: dict[str, Any]) -> None:
        """Forget memory and disk: the computer that runs the tests may be smaller than the one in the example."""
        configuration.get("defaults", {}).pop("machine", None)
        for machine in configuration["machines"].values():
            machine.pop("keep_free", None)
            machine.pop("wrap", None)
            machine["capacity"] = {
                "agent": 2,
                "cpu": 2,
                **{key: 1 for key in machine["capacity"] if key == "gpu"},
            }
        for item in (*configuration["providers"].values(), *configuration["gates"].values()):
            item["uses"] = {key: 1 for key in item.get("uses", {}) if key in ("cpu", "gpu")}

    def create_remote(self, root: Path, remote: Path) -> None:
        source = root / "source"
        source.mkdir()
        (source / "README").write_text("A project.\n")
        self.git(source, "init", "--quiet", "--initial-branch=main")
        self.git(source, "add", "--all")
        self.git(source, "commit", "--quiet", "--message", "chore: start")
        self.git(root, "clone", "--quiet", "--bare", str(source), str(remote))

    @contextlib.contextmanager
    def factory(self, configuration: dict[str, Any]) -> Iterator[None]:
        """Run the coordinator and one worker per machine until the block ends."""
        # Through JSON, because the configuration refuses the aliases YAML writes for a value that appears twice.
        path = make_home(self.home, yaml.safe_dump(json.loads(json.dumps(configuration)), sort_keys=False))
        stop = threading.Event()
        workers: list[threading.Thread] = []
        try:
            # The coordinator leaves first: it ends the waiting calls, so the workers end at once.
            with Coordinator(load(path).configuration, self.home) as coordinator:
                url, secret = f"http://127.0.0.1:{coordinator.port}", self.home / "secrets" / "worker"
                for name in configuration["machines"]:
                    settings = WorkerSettings(name, url, secret, self.home)
                    workers.append(threading.Thread(target=run, args=(settings, stop)))
                    workers[-1].start()
                try:
                    yield
                finally:
                    stop.set()
        finally:
            for worker in workers:
                worker.join()

    def ask(self, *arguments: str) -> Any:
        code, text, errors = self.run_command(*arguments, "--json")
        self.assertEqual((code, errors), (0, ""))
        return json.loads(text)

    def until(self, find: Callable[[], Any], what: str) -> Any:
        deadline = time.monotonic() + PATIENCE_S
        while not (found := find()):
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"waited {PATIENCE_S:g} s for {what}:\n{self.run_command('why', 'r-1')[1]}"
                )
            time.sleep(0.02)
        return found

    def git(self, folder: Path, *arguments: str) -> str:
        command = ["git", "-C", str(folder), *IDENTITY, *arguments]
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()

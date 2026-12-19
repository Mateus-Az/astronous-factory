"""One real factory in a temporary folder: a Git remote, a home, and the processes a person would start.

Everything goes through the `astronous` command. The only shortcuts are short leases and the scripted agent.
"""

import json
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any, TypeVar

import yaml

import astronous
from tests.e2e.ports import free_port
from tests.e2e.preparation import OWNER, configure, create_remote, git, quick_flow, replace_once
from tests.e2e.projects import Json, Sample
from tests.e2e.script import Script
from tests.e2e.system import person_environment

Found = TypeVar("Found")
PATIENCE_S = 90.0
_SOURCE = Path(astronous.__file__).resolve().parents[1]
_COMMAND_TIMEOUT_S = 30.0


class World:
    """Use it in a `with` block: leaving it ends every process that it or its agents started."""

    def __init__(self, sample: Sample, accounts: tuple[str, ...] = ("account-a",), machines: int = 1) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="astronous-e2e-", ignore_cleanup_errors=True)
        self.root = Path(self._temporary.name).resolve()
        self.sample, self.home, self.script = sample, self.root / "home", Script(self.root / "script")
        self.remote = self.root / "remote.git"
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self.url = f"http://127.0.0.1:{free_port()}"
        create_remote(self.root, sample, self.remote)
        self.astronous("init")
        names = [f"machine-{letter}" for letter in "abcdef"[:machines]]
        self.configuration = configure(
            sample, self.remote, self.script.folder, self.url.removeprefix("http://"), accounts, names
        )
        self.write_configuration()

    def __enter__(self) -> "World":
        # A test stopped from outside, as `timeout` does, must still end its factory.
        signal.signal(signal.SIGTERM, lambda _signal, _frame: sys.exit(1))
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        if error is not None:
            error.add_note(self.describe())
        for name in list(self._processes):
            self.kill(name)
        self.script.end_agents()
        self._temporary.cleanup()

    # What a person does

    def astronous(self, *arguments: str) -> str:
        done = self._run(*arguments)
        if done.returncode:
            raise AssertionError(f"astronous {' '.join(arguments)} refused: {done.stderr.strip()}")
        return done.stdout

    def refusal(self, *arguments: str) -> str:
        """Run a command that must be refused, and return what it says."""
        done = self._run(*arguments)
        if done.returncode != 1:
            raise AssertionError(f"astronous {' '.join(arguments)} ended with {done.returncode}, not with 1")
        return done.stderr

    def ask(self, *arguments: str) -> Any:
        return json.loads(self.astronous(*arguments, "--json"))

    def submit(self, request: str, title: str, plays: dict[str, list[Json]], *options: str) -> None:
        self.script.write(request, plays)
        done_when = ("--done-when", "the checks of the project pass")
        self.astronous("submit", self.sample.name, title, "--id", request, *done_when, *options)

    def question(self, purpose: str) -> Json:
        """Wait for a question to a person, and take the newest when there are several."""

        def find() -> Json | None:
            return max(self.open_questions(purpose), key=lambda item: item["asked_at"], default=None)

        return self.until(find, f"a question about {purpose}")

    def open_questions(self, purpose: str) -> list[Json]:
        return [item for item in self.ask("questions")["items"] if item["purpose"] == purpose]

    def answer(self, question: Json, choice: str, *options: str) -> None:
        basis = f"--basis={question['basis']}"
        self.astronous("answer", question["id"], choice, basis, "--by", OWNER, *options)

    def land(self, *requests: str) -> None:
        """Approve every batch until these requests are on main."""
        waiting = set(requests)

        def advance() -> bool:
            landed = self.ask("status", "--project", self.sample.name, "--stage", "main")["items"]
            waiting.difference_update(item["id"] for item in landed)
            if waiting:
                self._approve_newest()
            return not waiting

        self.until(advance, f"{', '.join(requests)} to land")

    def _approve_newest(self) -> None:
        """Another batch may land first; then the answer is refused and a person reads the questions again."""
        asked = self.open_questions("approve_batch")
        if asked:
            newest = max(asked, key=lambda item: item["asked_at"])
            done = self._run("answer", newest["id"], "approve", f"--basis={newest['basis']}", "--by", OWNER)
            if done.returncode and "Read the questions again" not in done.stderr:
                raise AssertionError(f"the approval was refused: {done.stderr.strip()}")

    # Processes

    def start(self, *machines: str) -> "World":
        self.start_coordinator()
        for machine in machines or ("machine-a",):
            self.start_worker(machine)
        return self

    def start_coordinator(self) -> None:
        self._launch("coordinator", "start")
        self.until(lambda: self._run("status").returncode == 0, "the coordinator to answer", running=False)

    def start_worker(self, machine: str) -> None:
        self._launch(machine, "worker", machine, "--url", self.url)

    def kill(self, name: str) -> None:
        """End a process the hard way, as a power cut would. Its agents go on, because nobody told them."""
        process = self._processes.pop(name)
        process.kill()
        process.wait()

    # What happened

    def starts(self, request: str, role: str = "builder") -> list[Json]:
        return self.script.starts(request, role)

    def stage(self, request: str) -> str:
        return str(self.ask("status", request)["stage"])

    def reaches(self, request: str, stage: str) -> None:
        self.until(lambda: self.stage(request) == stage, f"{request} to reach {stage}")

    def rules(self, request: str) -> list[str]:
        """The rules that decided about a request, in order, without the decisions to wait."""
        return [item["rule"] for item in self.decisions(request) if item["rule"]]

    def path(self, request: str) -> list[str]:
        """The stages it entered by its own rules, in order."""
        moves = [item["action"] for item in self.decisions(request) if item["outcome"] == "done"]
        return [action.removeprefix("move:") for action in moves if action.startswith("move:")]

    def jobs(self, request: str) -> list[Json]:
        found: list[Json] = self.ask("status", request)["jobs"]
        return found

    def decisions(self, request: str) -> list[Json]:
        found: list[Json] = self.ask("why", request)["items"]
        return found

    def git(self, *arguments: str) -> str:
        return git(self.remote, *arguments)

    def main(self) -> str:
        return self.git("rev-parse", "main")

    def file_on_main(self, name: str) -> str:
        return self.git("show", f"main:{name}")

    def until(
        self,
        find: Callable[[], Found | None],
        what: str,
        patience_s: float = PATIENCE_S,
        running: bool = True,
    ) -> Found:
        """Ask again until there is an answer."""
        deadline = time.monotonic() + patience_s
        while True:
            found = find()
            if found:
                return found
            ended = [name for name, process in self._processes.items() if process.poll() is not None]
            if ended:
                raise AssertionError(f"{ended[0]} ended while waiting for {what}:\n{self._log(ended[0])}")
            if time.monotonic() > deadline:
                raise AssertionError(f"waited {patience_s:.0f} s for {what}")
            time.sleep(0.1 if running else 0.05)

    def describe(self) -> str:
        """Everything a person needs to see why a scene failed."""
        parts = []
        for arguments in (("status",), ("questions",)):
            done = self._run(*arguments)
            parts.append(f"--- {arguments[0]}\n{done.stdout}{done.stderr}")
        for name in self.script.requests():
            parts.append(f"--- {name}\n{self._run('status', name).stdout}")
            parts.append(self._run("why", name).stdout[-3000:])
        parts += [f"--- log of {path.stem}\n{self._log(path.stem)}" for path in self.root.glob("*.log")]
        return "\n".join(parts)

    # Preparation and processes

    def write_configuration(self) -> None:
        # Through JSON, because the factory refuses the aliases YAML would use for a value that appears twice.
        plain = json.loads(json.dumps(self.configuration))
        (self.home / "astronous.yaml").write_text(yaml.safe_dump(plain, sort_keys=False), encoding="utf-8")

    def use_flow_file(self) -> None:
        """Keep the flow in a file of this home, as a person does who wants other rules."""
        (self.home / "flow.yaml").write_text(quick_flow(), encoding="utf-8")
        self.configuration["flows"] = {"quick": {"file": "flow.yaml"}}
        self.write_configuration()

    def change_flow(self, old: str, new: str) -> None:
        path = self.home / "flow.yaml"
        path.write_text(replace_once(path.read_text(encoding="utf-8"), old, new), encoding="utf-8")

    def _run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            _command(*arguments),
            env=self._environment(),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=_COMMAND_TIMEOUT_S,
        )

    def _launch(self, name: str, *arguments: str) -> None:
        with (self.root / f"{name}.log").open("ab") as log:
            self._processes[name] = subprocess.Popen(
                _command(*arguments),
                env=self._environment(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )

    def _environment(self) -> dict[str, str]:
        return {
            **person_environment(self.root),
            "ASTRONOUS_HOME": str(self.home),
            "PYTHONPATH": str(_SOURCE),
            "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
        }

    def _log(self, name: str) -> str:
        return (self.root / f"{name}.log").read_text(encoding="utf-8", errors="replace")[-3000:]


def _command(*arguments: str) -> list[str]:
    return [sys.executable, "-P", "-m", "astronous.cli", *arguments]

"""A small project in a temporary repository, and a pool for it, shared by the tests of `workspaces`."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from astronous.execution.system import long_form
from astronous.execution.workspaces import (
    Command,
    Ended,
    Limits,
    Pool,
    Ports,
    Project,
    Request,
    Settings,
    run_command,
)
from astronous.execution.workspaces.model import State

INSTALL = (
    "import os, pathlib; lock = pathlib.Path('deps.lock').read_text();"
    "d = pathlib.Path('installed'); d.mkdir(exist_ok=True); (d / 'library').write_text(lock);"
    "(d / 'tool').write_text('#!' + os.getcwd() + '/installed/python\\n'); (d / 'tool').chmod(0o755);"
    "(d / 'link').symlink_to(os.getcwd() + '/installed/library')"
)
UNLIMITED = Limits(copies=10_000, disk=1 << 50, keep_free=0, cache=1 << 40)


def git(folder: Path, *arguments: str) -> str:
    identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.com", "-c", "core.longpaths=true")
    command = ["git", "-C", str(folder), *identity, *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def python(script: str, *arguments: str) -> tuple[str, ...]:
    """Return a command that runs a small program, where a shell would not be found on every system."""
    return (sys.executable, "-c", script, *arguments)


def link_target(link: Path) -> Path:
    """Return where a link leads, without the prefix Windows adds to an absolute target."""
    return Path(str(link.readlink()).removeprefix("\\\\?\\"))


class Moment:
    """A clock that only moves when a test says so."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class PoolCase(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.repository = self.home / "web-shop"
        self.repository.mkdir()
        git(self.repository, "init", "--quiet", "--initial-branch=main")
        self.base = self.commit({"deps.lock": "v1", "app.txt": "one", ".gitignore": "*.log\n"})
        self.clock = Moment()
        self.commands: list[Command] = []
        self.project = Project(
            name="web-shop",
            repository=self.repository,
            base="main",
            prepare=((sys.executable, "-c", INSTALL),),
            key_files=("deps.lock",),
            ready=2,
        )
        self.pool = self.open()

    def commit(self, files: dict[str, str]) -> str:
        for name, text in files.items():
            path = long_form(self.repository / name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git(self.repository, "add", "--all")
        git(self.repository, "commit", "--quiet", "--message=change")
        return git(self.repository, "rev-parse", "HEAD")

    def open(self, limits: Limits = UNLIMITED, root: Path | None = None) -> Pool:
        def record(command: Command) -> Ended:
            self.commands.append(command)
            return run_command(command)

        ports = Ports(run=record, clock=self.clock, flush=lambda: None)
        settings = Settings(limits, lease_s=100, retry_after_s=60, projects={})
        return Pool(root or self.home / "pool", settings, ports)

    def ask(self, holder: str, commit: str = "", project: Project | None = None) -> Request:
        return Request(project or self.project, commit or self.base, holder)

    def states(self) -> list[State]:
        return [copy.state for copy in self.pool.store.copies()]

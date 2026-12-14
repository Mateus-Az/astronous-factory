"""What one cleanup run reads from: settings, facts and the outside world, each passed in so tests can replace it."""

import getpass
import os
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from astronous.common.clock import Clock
from astronous.safety.cleanup.config import Config
from astronous.safety.cleanup.facts import Facts, load_facts
from astronous.safety.cleanup.probe import ProcessTable, Runner, local_start_time, make_runner

BYTES_PER_GB = 1e9


@dataclass(frozen=True)
class Services:
    run: Runner
    clock: Clock = time.time
    sleep: Callable[[float], None] = time.sleep
    local_start: Callable[[int], float | None] = local_start_time
    free_bytes: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free
    own_pid: int = os.getpid()
    own_group: int = os.getpgrp() if sys.platform != "win32" else os.getpid()
    user: str = getpass.getuser()


@dataclass
class Context:
    config: Config
    facts: Facts
    services: Services
    table: ProcessTable

    @property
    def now(self) -> float:
        return self.services.clock()

    def protected_command(self, command: str) -> bool:
        """True for an agent or a connection: never signaled together with a group."""
        return bool(self.config.processes.protected_commands.search(command))

    def refresh(self) -> None:
        """Forget what was observed and read the facts again, so the next decision looks again."""
        self.table.refresh()
        self.facts = load_facts(self.config.facts.file, self.services.clock())


def build_context(config: Config, services: Services | None = None) -> Context:
    services = services or Services(run=make_runner(config.processes.remote_command))
    facts = load_facts(config.facts.file, services.clock())
    return Context(config, facts, services, ProcessTable(services.run))


def disk_path(ctx: Context) -> Path:
    """The directory whose disk matters: the first configured worktree or capture root that exists."""
    candidates = [ctx.config.worktrees.root, *ctx.config.captures.roots]
    return next((path for path in candidates if path and path.exists()), Path())

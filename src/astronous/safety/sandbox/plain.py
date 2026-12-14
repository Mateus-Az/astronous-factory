"""Runs a command with clean variables and limits per process, and nothing else. It hides no file and closes no network."""

import json
import sys
from pathlib import Path

from astronous.safety.sandbox.model import Launch, Limits, Plan, Protection, Stop

LAUNCHER = Path(__file__).with_name("launcher.py")


def with_process_limits(argv: tuple[str, ...], limits: Limits, memory: bool) -> tuple[str, ...]:
    """Prefix a command with limits that the kernel applies to each process apart, not to their sum."""
    values = {"nofile": limits.open_files, "fsize": limits.disk, "core": 0}
    if memory:
        values["data"] = limits.memory
    return (sys.executable, "-I", "-S", str(LAUNCHER), json.dumps(values), *argv)


class Plain:
    name = "plain"
    protections: frozenset[Protection] = frozenset()

    def launch(self, plan: Plan) -> Launch:
        folders = {"HOME": str(plan.folder / "home"), "TMPDIR": str(plan.folder / "tmp")}
        for folder in folders.values():
            Path(folder).mkdir(exist_ok=True)
        argv = with_process_limits(plan.command, plan.limits, memory=True)
        return Launch(argv, {**folders, **plan.environment})

    def end(self, plan: Plan) -> Stop | None:
        return None

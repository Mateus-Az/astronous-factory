"""Puts the sandbox of this machine in front of what a job runs, and reads back what was really enforced.

The sandbox itself starts outside, so its report and the results of the steps are out of reach of the job.
"""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import astronous
from astronous.adapters import Cause, Observation
from astronous.common.files import read_json
from astronous.common.paths import config_path
from astronous.safety.sandbox import Level, parse_level
from astronous.worker.context import JobContext

_PACKAGES = Path(astronous.__path__[0]).parent
_REFUSED_EXIT = 125
_MISSING_EXIT = 127
_STOPS = {"time": Cause.TIMEOUT, "memory": Cause.MEMORY}


@dataclass(frozen=True)
class Grants:
    """What a command may use beyond its workspace and what its role gives it."""

    read: tuple[Path, ...] = ()
    write: tuple[Path, ...] = ()
    variables: tuple[str, ...] = ()


@dataclass(frozen=True)
class Enforced:
    """What the sandbox did. `cause` is empty when what it ran ended by itself."""

    report: dict[str, Any]
    cause: Cause | None = None
    reason: str = ""


def sandboxed(context: JobContext, role: str, report: Path | str, grants: Grants) -> tuple[str, ...]:
    """Return what goes before a command; its workspace is the folder where it starts. Empty without a sandbox."""
    minimum = context.settings.sandbox
    if not minimum:
        return ()
    home = {"ASTRONOUS_HOME": str(context.tools.home)}
    command = [*own_command("safety.sandbox")]
    command += ["--config", str(config_path("sandbox", home)), "run", "--role", role, "--minimum", minimum]
    for option, values in (("--read", grants.read), ("--write", grants.write), ("--env", grants.variables)):
        for value in values:
            command += [option, str(value)]
    # `env` ends with 127 when the program does not exist inside; the sandbox alone ends like a failed check.
    return (*command, "--evidence", str(report), "--", "env", "--")


def own_command(module: str) -> tuple[str, ...]:
    """Return how to run a module of this installation from any environment, also from a checkout nobody installed.

    `-P` keeps the folder where it starts out of the module path, where a project could hide another package.
    """
    return ("env", f"PYTHONPATH={_PACKAGES}", sys.executable, "-P", "-m", f"astronous.{module}")


def own_program() -> tuple[Path, ...]:
    """Return the folders an agent needs to read its messages with this installation."""
    folders = {Path(sys.prefix), Path(sys.base_prefix), _PACKAGES}
    return tuple(sorted(folder for folder in folders if not folder.is_relative_to("/usr")))


def read_enforced(context: JobContext, seen: Observation, reports: Sequence[Path]) -> Enforced:
    """Say what protected a job: the weakest of its commands counts.

    A refusal of the sandbox is a fault of the machine, and what it stopped has no answer about the work.

    Args:
        context: The job.
        seen: How it ended.
        reports: The report that each command which started has to leave.
    """
    if not context.settings.sandbox:
        return Enforced({"level": "none"})
    found = [read_json(path) for path in reports if path.is_file()]
    ended_alone = seen.cause in (Cause.OK, Cause.EXIT, Cause.CRASH)
    codes = {seen.exit_code, *(step.exit_code for step in seen.steps)}
    refused = _REFUSED_EXIT in codes and not any(one["exit_code"] == _REFUSED_EXIT for one in found)
    if ended_alone and (refused or len(found) < len(reports)):
        reason = "the sandbox started nothing; run `astronous sandbox status` on this machine"
        return Enforced({"level": "none"}, Cause.LAUNCH, reason)
    if not found:
        return Enforced({"level": "unknown"})
    if ended_alone and _MISSING_EXIT in codes:
        reason = "a program does not exist inside the sandbox; add its folder to `toolchain` in sandbox.yaml"
        return Enforced({"level": found[0]["level"]}, Cause.LAUNCH, reason)
    level = min((parse_level(one["level"]) for one in found), default=Level.PLAIN)
    report = {
        "level": level.label,
        "backend": found[0]["backend"],
        "protections": sorted(set.intersection(*(set(one["protections"]) for one in found))),
        "refused_hosts": sorted({host for one in found for host in one["refused_hosts"]}),
    }
    created = sorted({path for one in found for path in one["protected_created"]})
    if created:
        # Git on this side would run what these files say.
        return Enforced(report, Cause.INVALID_OUTPUT, f"it created protected paths: {', '.join(created)}")
    stopped = next((one["stopped"] for one in found if one["stopped"]), None)
    if stopped and ended_alone:
        return Enforced(report, _STOPS.get(stopped, Cause.CRASH), f"the sandbox ended it: {stopped} limit")
    return Enforced(report)

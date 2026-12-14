"""Command line of the sandbox. It works as a prefix: what follows `--` runs inside.

Exit codes: the one of the command; 124 when a limit ended it; 125 when the sandbox refused to start it.
"""

import argparse
import os
import signal
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from astronous.common.errors import AstronousError
from astronous.common.files import write_json
from astronous.common.paths import config_path
from astronous.safety.sandbox.config import Config, load_config, parse_level
from astronous.safety.sandbox.errors import SandboxError
from astronous.safety.sandbox.machine import inspect
from astronous.safety.sandbox.model import Evidence, Level, Task, level_of
from astronous.safety.sandbox.sandbox import Sandbox, Streams

LIMIT_EXIT = 124
REFUSED_EXIT = 125


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sandbox", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--config", type=Path, help="settings file; default: the user's sandbox.yaml, if any")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status", help="try every backend and show what this machine can enforce")
    run = commands.add_parser("run", help="run a command inside the sandbox")
    run.add_argument("--role", required=True, help="role from the settings, such as builder or reviewer")
    run.add_argument("--workspace", type=Path, default=Path(), help="default: the current folder")
    run.add_argument(
        "--read", type=Path, action="append", default=[], metavar="PATH", help="one more readable path"
    )
    run.add_argument(
        "--write", type=Path, action="append", default=[], metavar="PATH", help="one more writable path"
    )
    run.add_argument(
        "--host", action="append", default=[], help="one more reachable host, as name or name:port"
    )
    run.add_argument("--env", action="append", default=[], metavar="NAME", help="one more variable to pass")
    run.add_argument("--minimum", default="plain", help="raise the required level: isolated or strict")
    run.add_argument("--evidence", type=Path, help="write what was enforced to this file, as JSON")
    run.add_argument("command", nargs=argparse.REMAINDER, metavar="-- command")
    return parser


def main(arguments: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    options = _parser().parse_args(arguments)
    try:
        config = load_config(options.config or config_path("sandbox", environ))
        if options.action == "status":
            return _status(config, environ)
        return _run(options, config, environ)
    except (AstronousError, OSError) as error:
        print(f"sandbox: {error}", file=sys.stderr)
        return REFUSED_EXIT


def _status(config: Config, environ: Mapping[str, str]) -> int:
    best = None
    for finding in inspect(config, environ):
        if finding.backend is None:
            print(f"{finding.name:18} unavailable  {finding.problem}")
            continue
        level = level_of(finding.backend.protections)
        best = level if best is None else max(best, level)
        print(f"{finding.name:18} {level.label:12} {', '.join(sorted(finding.backend.protections)) or '-'}")
    allowed = best is not None and best >= config.minimum
    print(
        f"required level: {config.minimum.label}; {'tasks can run' if allowed else 'every task is refused'}"
    )
    return 0 if allowed else REFUSED_EXIT


def _run(options: argparse.Namespace, config: Config, environ: Mapping[str, str]) -> int:
    missing = sorted(name for name in options.env if name not in environ)
    if missing:
        raise SandboxError(f"--env names variables that are not set: {', '.join(missing)}")
    command = options.command[1:] if options.command[:1] == ["--"] else options.command
    task = Task(
        role=options.role,
        workspace=options.workspace,
        command=tuple(command),
        readable=tuple(options.read),
        writable=tuple(options.write),
        hosts=tuple(options.host),
        environment={name: environ[name] for name in options.env},
    )
    minimum: Level = parse_level(options.minimum)
    signal.signal(signal.SIGTERM, _leave)
    evidence = Sandbox(config, environ).run(
        task, Streams(sys.stdout.buffer, sys.stderr.buffer, sys.stdin.buffer), minimum
    )
    if options.evidence:
        write_json(options.evidence, evidence.as_dict())
    _warn(evidence)
    return LIMIT_EXIT if evidence.stopped else evidence.exit_code


def _leave(number: int, _: object) -> None:
    """Unwind instead of dying, so that everything the command started is ended first."""
    raise SystemExit(128 + number)


def _warn(evidence: Evidence) -> None:
    if evidence.stopped:
        print(f"sandbox: ended by the {evidence.stopped} limit", file=sys.stderr)
    if evidence.refused_hosts:
        print(f"sandbox: refused hosts: {', '.join(evidence.refused_hosts)}", file=sys.stderr)
    if evidence.output_dropped:
        print(f"sandbox: dropped {evidence.output_dropped} bytes of output", file=sys.stderr)
    if evidence.protected_created:
        print(
            f"sandbox: protected paths were created: {', '.join(evidence.protected_created)}", file=sys.stderr
        )

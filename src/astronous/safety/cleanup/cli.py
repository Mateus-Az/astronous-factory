"""Command line of cleanup. `clean` lists; it removes only with `--apply`.

Exit codes: 0 done, 2 bad input or configuration, 3 facts too old to remove anything, 4 another cleanup is running.
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from astronous.common.errors import AstronousError, ConfigError
from astronous.common.paths import config_path, home
from astronous.safety.cleanup.audit import Scope
from astronous.safety.cleanup.config import load_config
from astronous.safety.cleanup.context import BYTES_PER_GB, Context, Services, build_context, disk_path
from astronous.safety.cleanup.errors import BusyError, FactsStaleError
from astronous.safety.cleanup.model import Audit, Execution, Kind, Verdict
from astronous.safety.cleanup.owners import Register
from astronous.safety.cleanup.service import Launch, clean_up, list_candidates, register_work

_KINDS = {"processes": Kind.PROCESS, "worktrees": Kind.WORKTREE, "captures": Kind.CAPTURE}


def _kinds(text: str) -> frozenset[Kind]:
    names = text.split(",")
    unknown = [name for name in names if name not in _KINDS]
    if unknown:
        raise argparse.ArgumentTypeError(f"unknown {unknown}; choose from {', '.join(_KINDS)}")
    return frozenset(_KINDS[name] for name in names)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cleanup", description=__doc__)
    parser.add_argument("--config", type=Path, help="settings file; default: the user's cleanup.yaml, if any")
    commands = parser.add_subparsers(dest="command", required=True)
    clean = commands.add_parser("clean", help="list what can be cleaned; remove it with --apply")
    clean.add_argument(
        "--only", type=_kinds, default=frozenset(Kind), help=f"comma list of {', '.join(_KINDS)}"
    )
    clean.add_argument("--owner", help="only what belongs to this request")
    clean.add_argument("--apply", action="store_true", help="remove what is safe, after looking again")
    clean.add_argument("--wide", action="store_true", help="with --apply: lift the volume brake")
    register = commands.add_parser("register", help="record remote work you just started")
    for name in ("work-id", "machine", "owner", "command-prefix", "folder"):
        register.add_argument(f"--{name}", required=True)
    for name in ("local-pid", "remote-pid", "deadline-seconds"):
        register.add_argument(f"--{name}", type=int, required=True)
    commands.add_parser("release", help="forget remote work that ended well").add_argument(
        "--work-id", required=True
    )
    commands.add_parser("space", help="print free disk space against the goal")
    return parser


def _print_audit(audit: Audit, out: TextIO) -> None:
    counts = (audit.count(v) for v in (Verdict.SAFE, Verdict.PROTECTED, Verdict.UNCERTAIN))
    print("{} safe, {} protected, {} uncertain".format(*counts), end="", file=out)
    print(f", reclaimable {audit.reclaimable_bytes / BYTES_PER_GB:.2f} GB, free {audit.free_gb} GB", file=out)
    if audit.facts_stale:
        print("WARNING: the facts are missing or old; --apply would refuse", file=out)
    for problem in audit.problems:
        print(f"WARNING: could not list {problem}", file=out)
    for entry in audit.entries:
        if entry.candidate.verdict is Verdict.SAFE:
            print(f"  [safe] {entry.candidate.kind.value:9} {entry.candidate.id}", file=out)


def _print_execution(execution: Execution, out: TextIO) -> None:
    removed, kept, failed = len(execution.removed), len(execution.kept), len(execution.failed)
    print(
        f"removed {removed}, kept {kept}, failed {failed}, freed {execution.freed_bytes / BYTES_PER_GB:.2f} GB",
        file=out,
    )
    for failure in execution.failed:
        print(f"  [failed] {failure['id']}: {failure['error']}", file=out)


def _run(ctx: Context, arguments: argparse.Namespace, out: TextIO) -> int:
    if arguments.command == "clean":
        scope = Scope(arguments.only, arguments.owner)
        if arguments.apply:
            audit, execution = clean_up(ctx, scope, wide=arguments.wide)
            _print_audit(audit, out)
            _print_execution(execution, out)
        else:
            _print_audit(list_candidates(ctx, scope), out)
    elif arguments.command == "register":
        fields = {k: v for k, v in vars(arguments).items() if k not in ("command", "config")}
        print(register_work(ctx, Launch(**fields)).work_id, file=out)
    elif arguments.command == "release":
        released = Register(ctx.config.data_dir).release(arguments.work_id)
        print("released" if released else "was not registered", file=out)
    else:
        free = ctx.services.free_bytes(disk_path(ctx)) / BYTES_PER_GB
        goal = ctx.config.captures.free_disk_goal_gb
        print(json.dumps({"free_gb": round(free, 1), "goal_gb": goal, "below_goal": free < goal}), file=out)
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    services: Services | None = None,
) -> int:
    """Run one command and return its exit code."""
    environ = os.environ if environ is None else environ
    out = stdout or sys.stdout
    arguments = _parser().parse_args(argv)
    try:
        if arguments.config and not arguments.config.is_file():
            raise ConfigError(
                f"{arguments.config} does not exist; check the --config path or omit it for defaults"
            )
        user_file = arguments.config or config_path("cleanup", environ)
        config = load_config(home(environ), user_file if user_file.exists() else None)
        return _run(build_context(config, services), arguments, out)
    except FactsStaleError as error:
        print(f"cleanup: {error}", file=sys.stderr)
        return 3
    except BusyError as error:
        print(f"cleanup: {error}", file=sys.stderr)
        return 4
    except (AstronousError, OSError) as error:
        print(f"cleanup: {error}", file=sys.stderr)
        return 2

"""Command line of onboarding: `add`, `check` and `doctor`. Exit codes: 0 done, 1 refused or a check failed, 2 usage, 3 unanswered."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from astronous.common.errors import AstronousError
from astronous.common.paths import home as factory_home
from astronous.config import FILE_NAME
from astronous.interface.onboarding import commands
from astronous.interface.onboarding.commands import Options
from astronous.interface.onboarding.host import Host, RealHost
from astronous.interface.onboarding.proposal import Answers
from astronous.interface.onboarding.runner import ProcessRunner, Runner
from astronous.interface.onboarding.terminal import Terminal


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m astronous.interface.onboarding", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="read a project and propose its configuration")
    _project_flags(add)
    add.add_argument("--name", help="name of the project (default: its folder)")
    add.add_argument("--repository", help="address Git fetches and pushes from")
    add.add_argument("--base", help="branch that receives the work, such as origin/main")
    add.add_argument(
        "--yes",
        action="store_true",
        help="write without asking; answers the confirmation, never a missing fact",
    )
    check = sub.add_parser("check", help="run the proposed commands in a temporary copy")
    _project_flags(check)
    check.add_argument("--allow-run", action="store_true", help="permission to run the commands")
    check.add_argument("--timeout", type=float, default=300.0, help="seconds each command may take")
    doctor = sub.add_parser("doctor", help="check the installation")
    doctor.add_argument("--home", type=Path, help="default: $ASTRONOUS_HOME or ~/.astronous")
    doctor.add_argument("--config", type=Path, help="default: astronous.yaml in the home")
    doctor.add_argument("--stacks", type=Path)
    doctor.add_argument("--json", action="store_true", dest="as_json")
    return parser


def _project_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("path", type=Path, help="the project folder; nothing in it is run")
    parser.add_argument("--config", type=Path, help="default: astronous.yaml in the home")
    parser.add_argument("--stacks", type=Path, help="a folder of extra stack files")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--no-input", action="store_true", help="never ask; for scripts")
    for kind in commands.COMMAND_FLAGS:
        parser.add_argument(f"--{kind}", help=f"the {kind} command, as you would type it (no shell reads it)")


def main(
    argv: Sequence[str] | None = None,
    host: Host | None = None,
    runner: Runner | None = None,
    terminal: Terminal | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    environment = os.environ if environ is None else environ
    terminal = terminal or Terminal()
    terminal.allow_questions = terminal.allow_questions and not getattr(args, "no_input", False)
    try:
        return _dispatch(args, host or RealHost(), runner or ProcessRunner(), terminal, environment)
    except AstronousError as error:
        terminal.warn(f"astronous: {error}")
        return commands.REFUSED
    except KeyboardInterrupt:
        terminal.warn("interrupted")
        return 130


def _dispatch(
    args: argparse.Namespace, host: Host, runner: Runner, terminal: Terminal, environ: Mapping[str, str]
) -> int:
    home = getattr(args, "home", None) or factory_home(environ)
    config = args.config or home / FILE_NAME
    if args.command == "doctor":
        return commands.doctor(
            home, config, host, terminal, args.as_json, commands.known_programs(args.stacks)
        )
    values = {kind: getattr(args, kind) for kind in commands.COMMAND_FLAGS}
    answers = Answers(
        name=getattr(args, "name", None),
        repository=getattr(args, "repository", None),
        base=getattr(args, "base", None),
        commands=commands.parse_commands(values) or None,
    )
    options = Options(
        path=args.path,
        answers=answers,
        config=config,
        stacks=args.stacks,
        yes=getattr(args, "yes", False),
        as_json=args.as_json,
        allow_run=getattr(args, "allow_run", False),
        timeout=getattr(args, "timeout", 300.0),
    )
    if args.command == "add":
        return commands.add(options, host, terminal)
    return commands.check(options, runner, terminal, environ)


def run() -> None:
    sys.exit(main())

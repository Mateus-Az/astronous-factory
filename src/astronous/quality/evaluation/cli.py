"""Command line of the evaluation: first campaign, proof of the cases, runs, comparison and recording."""

import argparse
import json
import os
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import FrameType
from typing import Any, NoReturn

from astronous.common import files
from astronous.common.commands import split_command
from astronous.common.errors import AstronousError, ConfigError
from astronous.quality.evaluation import service
from astronous.quality.evaluation.cases import BUILT_IN_NAME, load_cases
from astronous.quality.evaluation.comparison import Verdict
from astronous.quality.evaluation.proof import prove
from astronous.quality.evaluation.record import PastRequest, record
from astronous.quality.evaluation.report import render
from astronous.quality.evaluation.settings import load_settings
from astronous.quality.evaluation.trial import Bench
from astronous.quality.programs import STOP_SIGNALS

EXIT_OK, EXIT_WORSE, EXIT_USAGE, EXIT_NOT_ENOUGH, EXIT_INTERRUPTED = 0, 1, 2, 3, 130
STARTER = Path(__file__).with_name("starter.yaml")
_IGNORED = (".git", "__pycache__")


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run one command.

    Exit 0 for better, same, or done; 1 for worse or a case that proves nothing; 2 on bad input or a broken
    program; 3 for not enough data; 130 when interrupted.
    """
    args = _parser().parse_args(argv)
    if threading.current_thread() is threading.main_thread():
        for number in STOP_SIGNALS:
            signal.signal(number, _interrupt)
    try:
        return int(args.handler(args, environ))
    except AstronousError as error:
        print(f"evaluation: {error}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("evaluation: interrupted; run again to continue from the finished runs", file=sys.stderr)
        return EXIT_INTERRUPTED


def _interrupt(_signal: int, _frame: FrameType | None) -> NoReturn:
    raise KeyboardInterrupt


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m astronous.quality.evaluation",
        description="Tell whether a change of model, prompt, rule or policy made the factory better.",
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")
    init = commands.add_parser("init", help="write a first campaign that needs no agent")
    init.add_argument("folder", type=Path)
    init.set_defaults(handler=_init)
    verify = commands.add_parser("verify", help="prove that cases accept good answers and refuse bad ones")
    verify.add_argument("cases", nargs="*", default=[BUILT_IN_NAME], help="case folders; default: built-in")
    verify.set_defaults(handler=_verify)
    for name, handler, text in (
        ("run", _run, "run what is missing in a campaign and compare"),
        ("compare", _compare, "compare the runs already stored"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("campaign", type=Path)
        command.add_argument("--repetitions", type=int, help="runs of each case on each side")
        command.add_argument("--cost-limit", type=float, help="for the whole campaign, earlier runs included")
        command.add_argument("--state-dir", help="where runs are kept")
        command.add_argument("--json", action="store_true", help="print the comparison as JSON")
        command.set_defaults(handler=handler)
    _add_record(commands.add_parser("record", help="turn a past request of a repository into a case"))
    return parser


def _add_record(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("target", type=Path, help="new case folder")
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--start", required=True, help="commit the work started from")
    parser.add_argument("--accepted", required=True, help="commit that was accepted")
    parser.add_argument("--request-file", type=Path, required=True, help="the request as it was written")
    parser.add_argument("--tests", action="append", required=True, help="pattern of test files; repeatable")
    parser.add_argument("--check", required=True, help="command that runs the accepted tests")
    parser.add_argument("--setup", action="append", default=[], help="command that prepares the project")
    parser.set_defaults(handler=_record)


def _init(args: argparse.Namespace, _environ: Mapping[str, str]) -> int:
    target = args.folder / "campaign.yaml"
    if target.exists():
        raise ConfigError(f"{target} already exists; choose another folder")
    files.write_text(target, STARTER.read_text(encoding="utf-8"))
    print(f"wrote {target}")
    return EXIT_OK


def _verify(args: argparse.Namespace, _environ: Mapping[str, str]) -> int:
    failed = False
    with tempfile.TemporaryDirectory(prefix="evaluation-") as folder:
        bench = Bench(Path(folder), "", _IGNORED, 0.0, time.monotonic)
        for case in load_cases(args.cases, Path.cwd()):
            proof = prove(case, bench)
            failed = failed or bool(proof.problems)
            print(f"{case.name}: {'PROBLEM' if proof.problems else 'ok'} ({proof.solutions} solutions)")
            for problem in proof.problems:
                print(f"  {problem}")
    return EXIT_WORSE if failed else EXIT_OK


def _run(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    settings = load_settings(args.campaign, _overrides(args), environ)
    return _show(args, service.run(settings, lambda line: print(line, file=sys.stderr)))


def _compare(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    return _show(args, service.compare_stored(load_settings(args.campaign, _overrides(args), environ)))


def _record(args: argparse.Namespace, _environ: Mapping[str, str]) -> int:
    try:
        request = args.request_file.read_text(encoding="utf-8")
        check, setup = split_command(args.check), [split_command(command) for command in args.setup]
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read the request or a command: {error}") from error
    if not check or not all(setup):
        raise ConfigError("--check and --setup need a command")
    commands = tuple(tuple(command) for command in setup)
    past = PastRequest(
        args.repository, args.start, args.accepted, request, tuple(args.tests), tuple(check), commands
    )
    record(past, args.target)
    print(f"wrote {args.target}; now prove it: verify {args.target}")
    return EXIT_OK


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    given = {"repetitions": args.repetitions, "cost_limit": args.cost_limit}
    given["state_dir"] = str(Path(args.state_dir).absolute()) if args.state_dir else None
    return {key: value for key, value in given.items() if value is not None}


def _show(args: argparse.Namespace, answer: service.Answer) -> int:
    if args.json:
        print(json.dumps(answer.to_dict(), ensure_ascii=False, sort_keys=True))
    else:
        print(render(answer.campaign, answer.comparison, answer.agreement, answer.outcome), end="")
    codes = {Verdict.WORSE: EXIT_WORSE, Verdict.NOT_ENOUGH_DATA: EXIT_NOT_ENOUGH}
    return codes.get(answer.comparison.verdict, EXIT_OK)

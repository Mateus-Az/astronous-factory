"""Command line: reads a request, prints the decision, saves it on request. All wiring happens here."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from astronous.common.clock import Clock, system_clock
from astronous.common.errors import AstronousError, ConfigError
from astronous.planning.decomposer.model import REFUSED, QueueTask
from astronous.planning.decomposer.planner import decompose
from astronous.planning.decomposer.request import parse_request
from astronous.planning.decomposer.resume import ContinuationError, draft_continuation
from astronous.planning.decomposer.settings import Settings, load_settings
from astronous.planning.decomposer.store import read_queue, save_decision

EXIT_OK, EXIT_REFUSED, EXIT_FAILED = 0, 1, 2


def main(
    argv: Sequence[str] | None = None,
    clock: Clock = system_clock,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run a command and return the exit code: 0 accepted, 1 refused by a rule, 2 bad input or disk error."""
    args = _parser().parse_args(argv)
    out = stdout or sys.stdout
    try:
        settings = load_settings(args.config)
        queue = read_queue(settings.queue_file)
        if args.command == "continue":
            return _continue(args, settings, queue, out)
        text = (stdin or sys.stdin).read() if args.source == "-" else _read_text(args.source, "request file")
        decision = decompose(parse_request(text), queue, settings, clock())
        if decision.outcome != REFUSED and args.command == "save":
            save_decision(decision, settings)
        print(json.dumps(decision.to_dict(), ensure_ascii=False, indent=2), file=out)
        return EXIT_REFUSED if decision.outcome == REFUSED else EXIT_OK
    except ContinuationError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_REFUSED
    except (AstronousError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_FAILED


def _continue(args: argparse.Namespace, settings: Settings, queue: list[QueueTask], out: TextIO) -> int:
    task = next((entry for entry in queue if entry.id == args.task_id), None)
    if task is None:
        raise ContinuationError(f"task {args.task_id} is not in the queue")
    report = _read_text(args.report, "delivery report")
    draft = draft_continuation(task, report, {entry.id for entry in queue}, settings)
    print(json.dumps(draft, ensure_ascii=False, indent=2), file=out)
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="decomposer", description="Check, order and save a request cut into slices."
    )
    parser.add_argument("--config", type=Path, help="settings file; default is the user's decomposer.yaml")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("evaluate", "print the decision; save nothing"),
        ("save", "print the decision and save the plan"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("source", help="request file, or - for standard input")
    draft = commands.add_parser(
        "continue", help="draft a follow-up request from a delivery report; save nothing"
    )
    draft.add_argument("task_id", help="queued task whose report is read")
    draft.add_argument("--report", required=True, help="delivery report with a '## Remaining' section")
    return parser


def _read_text(path_text: str, kind: str) -> str:
    path = Path(path_text)
    if not path.is_file():
        hint = (
            "pass a YAML or JSON file, or '-' for standard input"
            if kind == "request file"
            else "check the --report path"
        )
        raise ConfigError(f"{kind} {path} does not exist; {hint}")
    return path.read_text(encoding="utf-8")
